"""Native ontology helpers in f1data.openmetadata and openmetadata/load_ontology.py, HTTP faked."""

import io
import json
import sys
import urllib.error
import urllib.parse
from pathlib import Path

import pytest
from rdflib import Graph

from f1data.openmetadata import (
    BINDING_COLUMNS,
    ConceptBinding,
    binding_request,
    ontology_header,
    ontology_request,
    read_bindings,
)

OM_DIR = Path(__file__).parents[1] / "openmetadata"
HOST = "http://om:8585/api"
TTL = """@prefix f1: <https://example.org/core#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<https://example.org/track> a owl:Ontology ; rdfs:label "Track" .
f1:Layout a owl:Class . f1:Corner a owl:Class .
f1:cornerNumber a owl:DatatypeProperty ; rdfs:domain f1:Corner .
"""


def row(concept="Corner", table="silver.corners", prop="cornerNumber", column="corner_number"):
    return dict(zip(BINDING_COLUMNS, (concept, table, prop, column)))


def test_header_names_the_ontology_and_its_classes_namespace():
    header = ontology_header(Graph().parse(data=TTL, format="turtle"))
    assert header == ("https://example.org/track", "Track", "https://example.org/core#")
    assert ontology_request("trial", header, "d") == {
        "name": "trial", "iri": "https://example.org/track", "namespace": "https://example.org/core#",
        "description": "d", "displayName": "Track"}


def test_header_refuses_a_file_without_one_ontology():
    with pytest.raises(ValueError, match="one owl:Ontology"):
        ontology_header(Graph().parse(data=TTL.replace("a owl:Ontology", "a owl:Thing"), format="turtle"))


def test_bindings_group_per_concept_and_table_in_file_order():
    rows = [row(), row(column="corner_letter", prop="cornerLetter"), row(prop="", column=""),
            row(concept="Layout", table="bronze.layouts", prop="", column="")]
    assert read_bindings(rows) == [
        ConceptBinding("Corner", "silver.corners", (("cornerNumber", "corner_number"), ("cornerLetter", "corner_letter"))),
        ConceptBinding("Layout", "bronze.layouts", ()),
    ]


@pytest.mark.parametrize("bad", [row(prop=""), row(column=""), row(table="corners"), row(concept="")])
def test_bindings_refuse_half_rows(bad):
    with pytest.raises(ValueError):
        read_bindings([bad])


def test_binding_request_pairs_property_ids_with_columns_and_leaves_out_empty_columns():
    assert binding_request("t1", [("p1", "c1")], 3) == {
        "expectedRevision": 3,
        "asset": {"assetType": "table", "assetId": "t1", "columns": [{"propertyId": "p1", "columnPath": ["c1"]}]}}
    assert binding_request("t1", [], 0) == {"expectedRevision": 0, "asset": {"assetType": "table", "assetId": "t1"}}


class FakeOntologyServer:
    """Just enough of OpenMetadata's ontology API to walk a load; records every request."""

    def __init__(self, tables):
        self.tables = tables  # FQN -> id
        self.requests = []

    def __call__(self, request):
        method, path = request.get_method(), request.full_url.removeprefix(HOST)
        body = json.loads(request.data) if request.data else None
        self.requests.append((method, path, body))
        route = path.split("?")[0]
        if method == "GET" and route.startswith("/v1/ontologies/name/"):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        if method == "GET" and route.startswith("/v1/tables/name/"):
            fqn = urllib.parse.unquote(route.removeprefix("/v1/tables/name/"))
            if fqn not in self.tables:
                raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
            reply = {"id": self.tables[fqn]}
        else:
            reply = {
                ("POST", "/v1/ontologies"): {"id": "o1", "fullyQualifiedName": "trial"},
                ("POST", "/v1/ontologies/o1/imports/preview"): {"changeSet": {"name": "cs", "operations": []}},
                ("POST", "/v1/ontologyChangeSets"): {"id": "cs1"},
                ("POST", "/v1/ontologyEditLocks/acquire"): {"version": 4},
                ("GET", "/v1/ontologyConcepts"): {"data": [{"name": "Corner", "id": "c1"}]},
                ("GET", "/v1/ontologyProperties"): {"data": [{"name": "cornerNumber", "id": "p1"}]},
                ("GET", "/v1/ontologyConcepts/c1/bindings"): {"revision": 2},
                ("GET", "/v1/ontologies/o1/state"): {"workingRevision": 9, "activationRevision": 0, "lastReleaseRevision": 0},
                ("POST", "/v1/ontologies/o1/releases"): {"id": "r1"},
            }.get((method, route), {})
        return io.BytesIO(json.dumps(reply).encode())



@pytest.fixture(scope="module")
def load_ontology():
    sys.path.insert(0, str(OM_DIR))
    try:
        import load_ontology
    finally:
        sys.path.remove(str(OM_DIR))
    return load_ontology


def _run(load_ontology, tmp_path, monkeypatch, fake, rows):
    ttl = tmp_path / "track.ttl"
    ttl.write_text(TTL, encoding="utf-8")
    csv_path = tmp_path / "bindings.csv"
    csv_path.write_text(",".join(BINDING_COLUMNS) + "\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
    monkeypatch.setattr(load_ontology.OpenMetadataApi, "__init__",
                        lambda self, host, token: (setattr(self, "host", HOST), setattr(self, "token", "x"),
                                                   setattr(self, "urlopen", fake))[0])
    monkeypatch.setenv("OM_BOT_JWT", "x")
    monkeypatch.setenv("GCP_PROJECT", "proj")
    return load_ontology.main(["trial", str(ttl), "--bindings", str(csv_path)])


def _steps(fake):
    return [(m, p.split("?")[0]) for m, p, _ in fake.requests if m != "GET"]


IMPORT_STEPS = [
    ("POST", "/v1/ontologies"), ("POST", "/v1/ontologies/o1/imports/preview"), ("POST", "/v1/ontologyChangeSets"),
    ("POST", "/v1/ontologyEditLocks/acquire"), ("POST", "/v1/ontologyChangeSets/cs1/apply"),
    ("DELETE", "/v1/ontologyEditLocks/ontologyChangeSet/cs1"),
]


def test_load_imports_through_a_locked_change_set_binds_and_activates(load_ontology, tmp_path, monkeypatch):
    fake = FakeOntologyServer({"f1data_bigquery.proj.silver.corners": "t1"})
    assert _run(load_ontology, tmp_path, monkeypatch, fake, ["Corner,silver.corners,cornerNumber,corner_number"]) == 0
    assert _steps(fake) == IMPORT_STEPS + [
        ("PUT", "/v1/ontologyConcepts/c1/bindings"),
        ("POST", "/v1/ontologies/o1/releases"), ("PUT", "/v1/ontologies/o1/activation"),
    ]
    sent = {(m, p.split("?")[0]): b for m, p, b in fake.requests}
    assert sent[("POST", "/v1/ontologyChangeSets/cs1/apply")]["lease"]["version"] == 4
    assert sent[("PUT", "/v1/ontologyConcepts/c1/bindings")] == binding_request("t1", [("p1", "corner_number")], 2)
    assert sent[("PUT", "/v1/ontologies/o1/activation")] == {"releaseId": "r1", "expectedActivationRevision": 0}


def test_load_with_a_failed_binding_is_not_activated(load_ontology, tmp_path, monkeypatch):
    fake = FakeOntologyServer({"f1data_bigquery.proj.silver.corners": "t1"})
    rows = ["Corner,silver.corners,cornerNumber,corner_number", "Corner,silver.missing"]  # short row: no ",,"
    assert _run(load_ontology, tmp_path, monkeypatch, fake, rows) == 1
    assert _steps(fake) == IMPORT_STEPS + [("PUT", "/v1/ontologyConcepts/c1/bindings")]


def test_a_failed_import_deletes_the_new_ontology(load_ontology, tmp_path, monkeypatch):
    class FailingPreview(FakeOntologyServer):
        def __call__(self, request):
            if request.full_url.endswith("/imports/preview"):
                self.requests.append((request.get_method(), request.full_url.removeprefix(HOST), None))
                raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(b"{}"))
            return super().__call__(request)

    fake = FailingPreview({})
    with pytest.raises(urllib.error.HTTPError):
        _run(load_ontology, tmp_path, monkeypatch, fake, [])
    assert _steps(fake)[-1] == ("DELETE", "/v1/ontologies/o1")
    assert "hardDelete=true" in fake.requests[-1][1]


def test_relative_iris_resolve_against_the_ontology_base(load_ontology):
    from f1data.ontology import ONTOLOGY_BASE
    text = load_ontology.absolute_turtle("@prefix owl: <http://www.w3.org/2002/07/owl#> .\n<core> a owl:Ontology .\n"
                                         "<core#Lap> a owl:Class .\n")
    assert f"<{ONTOLOGY_BASE}core#Lap>" in text or f"{ONTOLOGY_BASE}core#" in text
    assert "file:" not in text
