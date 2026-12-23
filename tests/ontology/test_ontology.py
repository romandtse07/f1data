import pytest
from rdflib import OWL, RDF, RDFS, Graph, Literal, URIRef

from f1data.ontology import CORE, F1, MAP, MAPPINGS, closure, inconsistencies, load

PROPERTY_TYPES = (OWL.ObjectProperty, OWL.DatatypeProperty)
# The OWL 2 datatype map's types this ontology may use as data ranges (xsd:date and gYear aren't in it).
OWL2_DATATYPES = {URIRef("http://www.w3.org/2001/XMLSchema#" + t)
                  for t in ("string", "integer", "decimal", "boolean", "dateTime")} | {RDFS.Literal}

INSTANCES = """
@prefix f1: <https://example.org/f1/core#> .
@prefix ex: <https://example.org/f1/test#> .
ex:s2024 a f1:Season .
ex:bahrain a f1:GrandPrix ; f1:inSeason ex:s2024 .
ex:race a f1:RaceSession ; f1:sessionOf ex:bahrain .
ex:car1 a f1:Car .
ex:entry a f1:Entry ; f1:entryIn ex:race ; f1:entryCar ex:car1 .
ex:stint1 a f1:Stint ; f1:onCompound f1:MEDIUM .
ex:lap5 a f1:Lap ; f1:ofEntry ex:entry ; f1:inStint ex:stint1 .
"""


@pytest.fixture(scope="module")
def core() -> Graph:
    return load()


def _classes(g):
    return {c for c in g.subjects(RDF.type, OWL.Class) if isinstance(c, URIRef)}


def _properties(g):
    return {p for t in PROPERTY_TYPES for p in g.subjects(RDF.type, t)}


def _terms(g):
    return _classes(g) | _properties(g) | set(g.subjects(RDF.type, OWL.NamedIndividual))


def test_turtle_parses(core):
    assert _classes(core) and _properties(core)
    assert load(CORE, MAPPINGS)


def test_every_term_has_one_english_label_and_comment(core):
    for term in _terms(core):
        for prop in (RDFS.label, RDFS.comment):
            values = list(core.objects(term, prop))
            assert len(values) == 1, f"{term} needs one {prop}"
            assert isinstance(values[0], Literal) and values[0].language == "en", term


def test_terms_are_in_the_core_namespace(core):
    for term in _terms(core):
        assert str(term).startswith(str(F1)), term


def test_domains_and_ranges_point_to_declared_classes(core):
    classes = _classes(core)
    for prop in _properties(core):
        for domain in core.objects(prop, RDFS.domain):
            assert domain in classes, f"{prop} domain {domain}"
        if (prop, RDF.type, OWL.ObjectProperty) in core:
            for range_ in core.objects(prop, RDFS.range):
                assert range_ in classes, f"{prop} range {range_}"


def test_data_ranges_are_owl2_datatypes(core):
    for prop in core.subjects(RDF.type, OWL.DatatypeProperty):
        for range_ in core.objects(prop, RDFS.range):
            assert range_ in OWL2_DATATYPES, f"{prop} range {range_}"


def test_no_property_is_both_object_and_data(core):
    assert not set(core.subjects(RDF.type, OWL.ObjectProperty)) & set(core.subjects(RDF.type, OWL.DatatypeProperty))


def test_transitive_properties_carry_no_cardinality(core):
    # OWL 2 DL: a transitive property is not simple, so it can't be functional.
    for prop in core.subjects(RDF.type, OWL.TransitiveProperty):
        assert (prop, RDF.type, OWL.FunctionalProperty) not in core, prop
        assert (prop, RDF.type, OWL.InverseFunctionalProperty) not in core, prop


def test_closure_is_consistent(core):
    assert inconsistencies(core) == []


def test_mappings_point_to_core_terms(core):
    mappings = load(MAPPINGS)
    known = _terms(core)
    for prop in (MAP.rowIs, MAP.identifies, MAP.holds):
        for target in mappings.objects(None, prop):
            assert target in known, f"{prop} -> {target}"
    for column, table in mappings.subject_objects(MAP.columnOf):
        assert (table, MAP.rowIs, None) in mappings, f"{column}: table {table} has no rowIs"


def test_track_crossings_mapping_names_its_openf1_sources():
    mappings = load(MAPPINGS)
    table = URIRef("https://example.org/f1/asset/bronze_multiviewer.track_crossings")
    sources = {str(s) for s in mappings.objects(table, MAP.builtFrom)}
    assert any("openf1" in s for s in sources)
    assert (table, MAP.rowIs, F1.SegmentCrossing) in mappings


def test_instances_are_consistent_and_infer_structure(core):
    g = load(CORE)
    g.parse(data=INSTANCES, format="turtle")
    assert inconsistencies(g) == []
    ex = "https://example.org/f1/test#"
    expanded = closure(g)
    # partOf is transitive; duringSession comes from ofEntry o entryIn.
    assert (URIRef(ex + "race"), F1.partOf, URIRef(ex + "s2024")) in expanded
    assert (URIRef(ex + "lap5"), F1.duringSession, URIRef(ex + "race")) in expanded
    assert (URIRef(ex + "stint1"), F1.stintLap, URIRef(ex + "lap5")) in expanded


@pytest.mark.parametrize(("bad", "expected"), [
    # A session can't be both a race and a sprint.
    ("ex:race a f1:SprintSession .", "Disjoint classes"),
    # A lap typed as a car: top-level groupings are disjoint.
    ("ex:lap5 a f1:Car .", "Disjoint classes"),
    # onCompound is functional and the compounds all different.
    ("ex:stint1 f1:onCompound f1:HARD .", "AllDifferent"),
    # sessionOf is functional, so the season becomes the meeting; a season is no meeting.
    ("ex:race f1:sessionOf ex:s2024 .", "Disjoint classes"),
])
def test_inconsistent_instances_are_flagged(bad, expected):
    g = load(CORE)
    g.parse(data=INSTANCES + bad, format="turtle")
    assert any(expected in m for m in inconsistencies(g)), bad


def test_owl_nothing_members_are_flagged():
    g = load(CORE)
    g.add((URIRef("https://example.org/f1/test#x"), RDF.type, OWL.Nothing))
    assert any("Nothing" in m for m in inconsistencies(g))
