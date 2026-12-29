"""Every code of the project's closed vocabularies has a meaning, or a reason for none, in mappings.ttl."""
import csv
from pathlib import Path

import pytest
from rdflib import OWL, RDF, RDFS, Graph, Literal, URIRef

from f1data.fia import decisions
from f1data.ontology import (
    CODE,
    CORE,
    F1,
    MAP,
    MAPPINGS,
    ONTOLOGY_BASE,
    closure,
    inconsistencies,
    load,
)

SEEDS = Path(__file__).parents[2] / "dbt" / "seeds"
# Seeds of codes (field, code, description), and what their fields' vocabularies start with.
CODE_SEEDS = {"documents/fia_document_codes.csv": "document", "race_control/race_control_codes.csv": "race_control"}


def _project_vocabularies() -> dict[str, set[str]]:
    found = {
        "decision_outcome": set(decisions.OUTCOMES),
        "decision_party_role": set(decisions.ROLES),
        "decision_penalty_type": set(decisions.PENALTY_TYPES),
        "decision_penalised": set(decisions.PENALISED),
        "decision_unit": set(decisions.UNITS),
        "decision_regulation": set(decisions.REGULATIONS),
        "decision_citation_role": set(decisions.CITATION_ROLES),
    }
    for seed, prefix in CODE_SEEDS.items():
        with (SEEDS / seed).open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                found.setdefault(f"{prefix}_{row['field']}", set()).add(row["code"])
    return found


VOCABULARIES = _project_vocabularies()


@pytest.fixture(scope="module")
def mappings() -> Graph:
    return load(MAPPINGS)


def test_every_code_seed_is_listed():
    seeds = set()
    for path in SEEDS.rglob("*.csv"):
        with path.open(encoding="utf-8", newline="") as f:
            if next(csv.reader(f))[:2] == ["field", "code"]:
                seeds.add(path.relative_to(SEEDS).as_posix())
    assert seeds == set(CODE_SEEDS)


def test_mapped_vocabularies_are_the_projects(mappings):
    mapped = {str(v).removeprefix(str(CODE)) for v in mappings.subjects(RDF.type, MAP.Vocabulary)}
    assert mapped == set(VOCABULARIES)


@pytest.mark.parametrize("name", sorted(VOCABULARIES))
def test_every_code_has_a_meaning_or_a_reason_for_none(mappings, name):
    vocabulary = CODE[name]
    entries = {str(c).removeprefix(f"{vocabulary}/"): c for c in mappings.subjects(MAP.codeOf, vocabulary)}
    whole = [*mappings.objects(vocabulary, MAP.holds), *mappings.objects(vocabulary, MAP.noClass)]
    if whole:
        assert len(whole) == 1 and not entries, f"{name}: say it for the vocabulary or for each code, not both"
        return
    codes = VOCABULARIES[name]
    assert not codes - set(entries), f"{name}: codes missing from mappings.ttl"
    assert not set(entries) - codes, f"{name}: codes in mappings.ttl that no longer exist"
    for code, entry in entries.items():
        said = [*mappings.objects(entry, MAP.means), *mappings.objects(entry, MAP.noClass)]
        assert len(said) == 1, f"{name}/{code}: needs one map:means or map:noClass"


def test_meanings_are_core_terms(mappings):
    core = load(CORE)
    terms = {t for kind in (OWL.Class, OWL.ObjectProperty) for t in core.subjects(RDF.type, kind)}
    for code, term in mappings.subject_objects(MAP.means):
        assert term in terms, f"{code} -> {term}"
    for vocabulary in mappings.subjects(RDF.type, MAP.Vocabulary):
        for prop in mappings.objects(vocabulary, MAP.holds):
            assert (prop, RDF.type, OWL.DatatypeProperty) in core, f"{vocabulary} -> {prop}"


PENALTIES = """
@prefix f1: <core#> .
@prefix ex: <test#> .
ex:entry a f1:Entry . ex:team a f1:Team . ex:principal a f1:Person . ex:driver a f1:Driver .
ex:grid a f1:GridPenalty ; f1:penalisesEntry ex:entry .
ex:fine a f1:Fine ; f1:penalisesTeam ex:team .
ex:reprimand a f1:Reprimand ; f1:penalisesPerson ex:principal .
ex:points a f1:PenaltyPoints ; f1:penalisesPerson ex:driver .
"""


def test_penalties_fall_on_entries_teams_and_people():
    g = load(CORE)
    g.parse(data=PENALTIES, format="turtle", publicID=ONTOLOGY_BASE)
    assert inconsistencies(g) == []
    ex = ONTOLOGY_BASE + "test#"
    assert (URIRef(ex + "fine"), F1.penalises, URIRef(ex + "team")) in closure(g)


@pytest.mark.parametrize("bad", [
    "ex:fine f1:penalisesPerson ex:team .",      # a team is no person
    "ex:fine f1:penalisesEntry ex:entry .",      # one penalty, two parties
    "ex:fine a f1:PenaltyPoints .",              # two types of penalty at once
    "ex:odd a f1:Fine ; f1:penalises ex:lap . ex:lap a f1:Lap .",    # a lap is no party
    "ex:odd a f1:Fine ; f1:penalises ex:car . ex:car a f1:Car .",
])
def test_wrongly_placed_penalties_are_flagged(bad):
    g = load(CORE)
    g.parse(data=PENALTIES + bad, format="turtle", publicID=ONTOLOGY_BASE)
    assert any("Disjoint" in m for m in inconsistencies(g)), bad


def test_a_penalised_party_of_unknown_type_is_no_clash():
    g = load(CORE)
    g.parse(data=PENALTIES + "ex:odd a f1:Fine ; f1:penalises ex:someone .", format="turtle", publicID=ONTOLOGY_BASE)
    assert inconsistencies(g) == []


def test_penalty_types_and_who_they_are_on_fit_together(mappings):
    # A decision's penalty has both codes: one of every pair, all in one graph.
    g = load(CORE)
    expanded = closure(g)
    test = ONTOLOGY_BASE + "test#"
    no_penalty = set()
    for kind in decisions.PENALTY_TYPES:
        entry = CODE[f"decision_penalty_type/{kind}"]
        cls = mappings.value(entry, MAP.means)
        if cls != F1.Penalty and (cls, RDFS.subClassOf, F1.Penalty) not in expanded:
            no_penalty.add(kind)
            continue
        for on in decisions.PENALISED:
            prop = mappings.value(CODE[f"decision_penalised/{on}"], MAP.means)
            penalty = URIRef(f"{test}{kind}_{on}")
            g.add((penalty, RDF.type, cls))
            g.add((penalty, prop, URIRef(test + on)))
    assert inconsistencies(g) == []
    # The one type that is no Penalty; its note says the penalised properties don't apply.
    assert no_penalty == {"lap_time_deleted"}
    assert "decision_penalised" in mappings.value(CODE["decision_penalty_type/lap_time_deleted"], MAP.note)


def test_one_deletion_can_take_two_laps(mappings):
    # affected_laps gives a "(NEXT LAP)" deletion a lap and a next_lap.
    g = load(CORE)
    test = ONTOLOGY_BASE + "test#"
    g.add((URIRef(test + "deletion"), RDF.type, F1.LapDeletion))
    for number, role in ((5, "lap"), (6, "next_lap")):
        lap = URIRef(f"{test}lap{number}")
        g.add((URIRef(test + "deletion"), mappings.value(CODE[f"race_control_lap_role/{role}"], MAP.means), lap))
        g.add((lap, F1.lapNumber, Literal(number)))
    assert inconsistencies(g) == []
