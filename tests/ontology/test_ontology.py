import re

import numpy as np
import pytest
from rdflib import OWL, RDF, RDFS, Graph, Literal, URIRef
from rdflib.compare import isomorphic

from f1data.ontology import (
    CORE,
    F1,
    MAP,
    MAPPINGS,
    ONTOLOGY_BASE,
    closure,
    export,
    inconsistencies,
    load,
)

PROPERTY_TYPES = (OWL.ObjectProperty, OWL.DatatypeProperty)
# The OWL 2 datatype map's types this ontology may use as data ranges (xsd:date and gYear aren't in it).
OWL2_DATATYPES = {URIRef("http://www.w3.org/2001/XMLSchema#" + t)
                  for t in ("string", "integer", "decimal", "double", "boolean", "dateTime")} | {RDFS.Literal}

INSTANCES = """
@prefix f1: <core#> .
@prefix ex: <test#> .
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
        assert any((table, p, None) in mappings for p in (MAP.rowIs, MAP.noClass)), f"{column}: {table} has no entry"


def test_track_crossings_mapping_names_its_openf1_sources():
    mappings = load(MAPPINGS)
    table = URIRef(ONTOLOGY_BASE + "asset/bronze.track__crossings")
    sources = {str(s) for s in mappings.objects(table, MAP.builtFrom)}
    assert any("openf1" in s for s in sources)
    assert (table, MAP.rowIs, F1.SegmentCrossing) in mappings


def test_instances_are_consistent_and_infer_structure(core):
    g = load(CORE)
    g.parse(data=INSTANCES, format="turtle", publicID=ONTOLOGY_BASE)
    assert inconsistencies(g) == []
    ex = ONTOLOGY_BASE + "test#"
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
    g.parse(data=INSTANCES + bad, format="turtle", publicID=ONTOLOGY_BASE)
    assert any(expected in m for m in inconsistencies(g)), bad


def test_an_infringement_is_a_decision_document_and_no_summons():
    g = load(CORE)
    doc = URIRef(ONTOLOGY_BASE + "test#doc")
    g.add((doc, RDF.type, F1.InfringementDecision))
    assert inconsistencies(g) == []
    assert (doc, RDF.type, F1.DecisionDocument) in closure(g)
    g.add((doc, RDF.type, F1.Summons))
    assert any("isjoint" in m for m in inconsistencies(g))


def test_owl_nothing_members_are_flagged():
    g = load(CORE)
    g.add((URIRef(ONTOLOGY_BASE + "test#x"), RDF.type, OWL.Nothing))
    assert any("Nothing" in m for m in inconsistencies(g))


def test_holds_follows_the_mapping_convention(core):
    # holds is a datatype property of the identified class, else of the row class or one another column identifies.
    mappings = load(MAPPINGS)
    expanded = closure(core)
    for column, prop in mappings.subject_objects(MAP.holds):
        if (column, MAP.columnOf, None) not in mappings:
            continue  # a vocabulary: test_vocabularies.py
        assert (prop, RDF.type, OWL.DatatypeProperty) in core, f"{column}: {prop} is no datatype property"
        targets = set(mappings.objects(column, MAP.identifies))
        assert len(targets) <= 1, column
        if not targets:
            table = mappings.value(column, MAP.columnOf)
            targets = {*mappings.objects(table, MAP.rowIs),
                       *(c for other in mappings.subjects(MAP.columnOf, table) for c in mappings.objects(other, MAP.identifies))}
        for domain in core.objects(prop, RDFS.domain):
            related = any((target, RDFS.subClassOf, domain) in expanded
                          or (domain, RDFS.subClassOf, target) in expanded or domain == target for target in targets)
            assert related, f"{column}: {prop} domain {domain} doesn't fit {sorted(targets)}"


LAP = INSTANCES + "\nex:lap5 f1:lapNumber "


@pytest.mark.parametrize(("values", "expected"), [
    ("5, 6 .", "Functional property"),
    ('"five" .', "not of its range"),
    ('"five"^^<http://www.w3.org/2001/XMLSchema#integer> .', "Ill-typed"),
    ("ex:car1 .", "non-literal"),
])
def test_data_value_clashes_are_flagged(values, expected):
    g = load(CORE)
    g.parse(data=LAP + values, format="turtle", publicID=ONTOLOGY_BASE)
    assert any(expected in m for m in inconsistencies(g)), values


@pytest.mark.parametrize("extra", [
    # One value in two lexical forms is one value.
    'ex:lap5 f1:lapNumber 5, "05"^^<http://www.w3.org/2001/XMLSchema#integer> .',
    "ex:lap5 f1:lapDuration 91.2e0, 9.12e1 .",
    # A derived type fits its ancestor's range: xsd:int is an xsd:integer.
    'ex:lap5 f1:lapNumber "5"^^<http://www.w3.org/2001/XMLSchema#int> .',
    # name has no domain and an xsd:string range: a plain string fits.
    'ex:car1 f1:name "Red Bull" .',
])
def test_well_typed_data_values_pass(extra):
    g = load(CORE)
    g.parse(data=INSTANCES + extra, format="turtle", publicID=ONTOLOGY_BASE)
    assert inconsistencies(g) == []


def test_integer_on_a_double_range_is_flagged():
    # OWL keeps xsd:double apart from xsd:integer and xsd:decimal.
    g = load(CORE)
    g.parse(data=INSTANCES + "ex:lap5 f1:lapDuration 91 .", format="turtle", publicID=ONTOLOGY_BASE)
    assert any("not of its range" in m for m in inconsistencies(g))


def test_float_values_pass_on_every_double_property(core):
    double = URIRef("http://www.w3.org/2001/XMLSchema#double")
    props = sorted(core.subjects(RDFS.range, double))
    assert {F1.lapDuration, F1.lapLength, F1.points, F1.startDistance, F1.endDistance,
            F1.atDistance, F1.stopDuration} <= set(props)
    for i, prop in enumerate(props):
        g = load(CORE)
        subject = URIRef(f"{ONTOLOGY_BASE}test#x{i}")
        for domain in core.objects(prop, RDFS.domain):
            g.add((subject, RDF.type, domain))
        g.add((subject, prop, Literal(91.25)))  # rdflib types a Python float xsd:double
        assert inconsistencies(g) == [], prop


CARS = """
@prefix f1: <core#> .
@prefix ex: <test#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
ex:s2024 a f1:Season . ex:s2025 a f1:Season .
ex:mercedes a f1:Team . ex:ferrari a f1:Team .
ex:car44_2024 a f1:Car ; f1:carNumber 44 ; f1:carSeason ex:s2024 ; f1:carOf ex:mercedes .
ex:car44_2025 a f1:Car ; f1:carNumber 44 ; f1:carSeason ex:s2025 ; f1:carOf ex:ferrari .
"""


def test_season_scoped_cars_with_one_number_stay_distinct():
    g = load(CORE)
    g.parse(data=CARS, format="turtle", publicID=ONTOLOGY_BASE)
    assert inconsistencies(g) == []
    expanded = closure(g)
    ex = ONTOLOGY_BASE + "test#"
    for a, b in (("car44_2024", "car44_2025"), ("mercedes", "ferrari")):
        assert (URIRef(ex + a), OWL.sameAs, URIRef(ex + b)) not in expanded


def test_car_key_merges_one_car_named_twice():
    g = load(CORE)
    g.parse(data=CARS + "ex:other44 a f1:Car ; f1:carNumber 44 ; f1:carSeason ex:s2024 ; f1:carOf ex:mercedes .",
            format="turtle", publicID=ONTOLOGY_BASE)
    ex = ONTOLOGY_BASE + "test#"
    assert (URIRef(ex + "other44"), OWL.sameAs, URIRef(ex + "car44_2024")) in closure(g)


def test_one_car_on_two_known_teams_is_flagged():
    g = load(CORE)
    g.parse(data=CARS + "ex:car44_2024 f1:carOf ex:ferrari . ex:mercedes owl:differentFrom ex:ferrari .",
            format="turtle", publicID=ONTOLOGY_BASE)
    assert inconsistencies(g)


def test_scoped_identities_are_scoped_in_mappings(core):
    # A column identifying a keyed class covers the key with holds and scopedBy; segments need their layout.
    mappings = load(MAPPINGS)
    keys = {cls: set(core.items(key)) for cls, key in core.subject_objects(OWL.hasKey)}
    keys[F1.TrackSegment] = {F1.segmentOf}
    for column, cls in mappings.subject_objects(MAP.identifies):
        if cls not in keys:
            continue
        covered = {p for prop in (MAP.holds, MAP.scopedBy, MAP.keyNotInTable)
                   for p in mappings.objects(column, prop)}
        if (column, MAP.keyNotInTable, None) in mappings:
            assert (column, MAP.note, None) in mappings, f"{column}: say why a key part is missing"
        assert keys[cls] <= covered, f"{column} identifies {cls} without {keys[cls] - covered}"


def _same(g: Graph, a: str, b: str) -> bool:
    ex = ONTOLOGY_BASE + "test#"
    return (URIRef(ex + a), OWL.sameAs, URIRef(ex + b)) in closure(g)


def test_cars_of_one_team_and_season_stay_distinct():
    # The key's last part (carNumber) counts; owlrl's own prp-key skipped it.
    g = load(CORE)
    g.parse(data=CARS + "ex:car63 a f1:Car ; f1:carNumber 63 ; f1:carSeason ex:s2024 ; f1:carOf ex:mercedes .",
            format="turtle", publicID=ONTOLOGY_BASE)
    assert inconsistencies(g) == []
    assert not _same(g, "car63", "car44_2024")


def test_laps_of_one_entry_stay_distinct_and_a_duplicate_merges():
    g = load(CORE)
    g.parse(data=INSTANCES + "ex:lap6 a f1:Lap ; f1:ofEntry ex:entry ; f1:lapNumber 6 . "
            "ex:lap5 f1:lapNumber 5 . ex:lap5b a f1:Lap ; f1:ofEntry ex:entry ; f1:lapNumber 5 .",
            format="turtle", publicID=ONTOLOGY_BASE)
    assert inconsistencies(g) == []
    assert not _same(g, "lap5", "lap6")
    assert _same(g, "lap5", "lap5b")


def test_a_key_merge_feeds_back_into_reasoning():
    # The merged lap inherits lap5's stint, so a second stint on it clashes via inStint and the compounds.
    g = load(CORE)
    g.parse(data=INSTANCES + "ex:lap5 f1:lapNumber 5 . ex:stint2 a f1:Stint ; f1:onCompound f1:HARD . "
            "ex:lap5b a f1:Lap ; f1:ofEntry ex:entry ; f1:lapNumber 5 ; f1:inStint ex:stint2 .",
            format="turtle", publicID=ONTOLOGY_BASE)
    assert any("AllDifferent" in m for m in inconsistencies(g))


LAYOUTS = """
@prefix f1: <core#> .
@prefix ex: <test#> .
ex:bahrain a f1:Circuit .
ex:gp a f1:Layout ; f1:layoutOf ex:bahrain ; f1:layoutYear 2020 ; f1:layoutName "Grand Prix" .
ex:outer a f1:Layout ; f1:layoutOf ex:bahrain ; f1:layoutYear 2020 ; f1:layoutName "Outer" .
"""


def test_two_layouts_of_one_circuit_and_year_stay_distinct():
    g = load(CORE)
    g.parse(data=LAYOUTS, format="turtle", publicID=ONTOLOGY_BASE)
    assert inconsistencies(g) == []
    assert not _same(g, "gp", "outer")
    g.parse(data=LAYOUTS + 'ex:gp2 a f1:Layout ; f1:layoutOf ex:bahrain ; f1:layoutYear 2020 ; f1:layoutName "Grand Prix" .',
            format="turtle", publicID=ONTOLOGY_BASE)
    assert _same(g, "gp", "gp2")


def test_float32_values_go_in_as_double_and_xsd_float_is_flagged():
    g = load(CORE)
    g.parse(data=LAYOUTS, format="turtle", publicID=ONTOLOGY_BASE)
    ex = ONTOLOGY_BASE + "test#"
    g.add((URIRef(ex + "gp"), F1.lapLength, Literal(float(np.float32(5412.3)))))
    assert inconsistencies(g) == []
    g.add((URIRef(ex + "outer"), F1.lapLength,
           Literal("3543.4", datatype=URIRef("http://www.w3.org/2001/XMLSchema#float"))))
    assert any("not of its range" in m for m in inconsistencies(g))


W3C = "http://www.w3.org/"


def _iris(g: Graph) -> set[URIRef]:
    return {node for triple in g for node in triple if isinstance(node, URIRef)}


def test_the_address_is_written_only_in_ontology_base():
    # In the .ttl files every IRI is relative, but for the W3C vocabularies' prefixes.
    files = sorted(CORE.parent.glob("*.ttl"))
    assert {CORE, MAPPINGS} <= set(files)
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert ONTOLOGY_BASE not in text, path.name
        absolute = [iri for iri in re.findall(r"<([a-z][a-z0-9+.-]*:[^>\s]*)>", text) if not iri.startswith(W3C)]
        assert absolute == [], path.name


def test_every_loaded_iri_is_under_ontology_base():
    ours = {iri for iri in _iris(load(CORE, MAPPINGS)) if not iri.startswith(W3C)}
    assert {F1.Lap, MAP.holds, URIRef(ONTOLOGY_BASE + "core")} <= ours
    assert [iri for iri in ours if not iri.startswith(ONTOLOGY_BASE)] == []


def test_export_writes_absolute_iris(tmp_path):
    written = export(tmp_path / "out")
    assert [p.name for p in written] == [CORE.name, MAPPINGS.name]
    for source, path in zip((CORE, MAPPINGS), written, strict=True):
        # Read as another tool would, from another address.
        there = Graph().parse(path, format="turtle", publicID="https://elsewhere.example/")
        assert isomorphic(there, load(source))


def test_export_wont_overwrite_the_sources():
    with pytest.raises(ValueError, match="overwrite"):
        export(CORE.parent)
