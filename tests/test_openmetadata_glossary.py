import pytest
from rdflib import Graph

from f1data import ontology
from f1data.openmetadata import (
    GLOSSARY,
    PROPERTIES_TERM,
    glossary_term_fqns,
    glossary_term_request,
    glossary_terms,
)

TTL = """
@prefix : <http://example.org/f1#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
:Event a owl:Class ; rdfs:label "Event" ; rdfs:comment "Something that happens." .
:Lap a owl:Class ; rdfs:subClassOf :Event , [ a owl:Restriction ; owl:onProperty :lapNumber ; owl:cardinality 1 ] ;
  rdfs:label "Lap" ; skos:altLabel "Tour" .
:lapNumber a owl:DatatypeProperty ; rdfs:comment "Count from 1." .
:Compound a owl:Class .
:SOFT a owl:NamedIndividual , :Compound .
:hasLap a owl:ObjectProperty .
"""


def _terms(ttl=TTL):
    return glossary_terms(Graph().parse(data=ttl, format="turtle"))


def test_terms_put_parents_first_and_keep_only_named_things():
    terms = _terms()
    names = [t.name for t in terms]
    assert set(names) == {"Event", "Lap", "Compound", "SOFT", PROPERTIES_TERM, "lapNumber"}
    assert names.index("Event") < names.index("Lap")
    by_name = {t.name: t for t in terms}
    assert by_name["Lap"].parent == "Event"  # the restriction is not a parent
    assert by_name["SOFT"].parent == "Compound"
    assert by_name["lapNumber"].parent == PROPERTIES_TERM
    assert by_name["Lap"].synonyms == ("Tour",)
    assert by_name["Lap"].description == "Lap"  # no comment: the label stands in
    assert by_name["Compound"].description == "Compound"
    assert by_name["Lap"].iri == "http://example.org/f1#Lap"


def test_term_names_that_differ_only_by_case_are_refused():
    with pytest.raises(ValueError, match="case"):
        _terms(TTL + ":lap a owl:DatatypeProperty .")


def test_fqns_follow_the_parents_and_requests_name_the_parent_by_fqn():
    terms = _terms()
    fqns = glossary_term_fqns(terms)
    assert fqns["Lap"] == f"{GLOSSARY}.Event.Lap"
    assert fqns["lapNumber"] == f"{GLOSSARY}.{PROPERTIES_TERM}.lapNumber"
    body = glossary_term_request(next(t for t in terms if t.name == "Lap"), fqns)
    assert body == {"glossary": GLOSSARY, "name": "Lap", "description": "Lap", "parent": f"{GLOSSARY}.Event",
                    "iri": "http://example.org/f1#Lap", "displayName": "Lap", "synonyms": ["Tour"]}


def test_core_ontology_becomes_one_term_per_class_property_and_individual():
    from rdflib import OWL, RDF, URIRef
    graph = ontology.load()
    expected = (sum(isinstance(c, URIRef) for c in graph.subjects(RDF.type, OWL.Class))
                + len(set(graph.subjects(RDF.type, OWL.DatatypeProperty)))
                + len(set(graph.subjects(RDF.type, OWL.NamedIndividual))) + 1)
    assert len(glossary_terms(graph)) == expected
