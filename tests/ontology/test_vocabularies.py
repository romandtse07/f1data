"""Every code of the project's closed vocabularies has a meaning, or a reason for none, in mappings.ttl."""
import csv
from pathlib import Path

import pytest
from rdflib import OWL, RDF, Graph, Namespace, URIRef

from f1data.fia import decisions
from f1data.ontology import CORE, F1, MAP, MAPPINGS, closure, inconsistencies, load

CODE = Namespace("https://romandtse07.github.io/f1data/ontology/code/")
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
@prefix f1: <https://romandtse07.github.io/f1data/ontology/core#> .
@prefix ex: <https://romandtse07.github.io/f1data/ontology/test#> .
ex:entry a f1:Entry . ex:team a f1:Team . ex:principal a f1:Person . ex:driver a f1:Driver .
ex:grid a f1:GridPenalty ; f1:penalisesEntry ex:entry .
ex:fine a f1:Fine ; f1:penalisesTeam ex:team .
ex:reprimand a f1:Reprimand ; f1:penalisesPerson ex:principal .
ex:points a f1:PenaltyPoints ; f1:penalisesPerson ex:driver .
"""


def test_penalties_fall_on_entries_teams_and_people():
    g = load(CORE)
    g.parse(data=PENALTIES, format="turtle")
    assert inconsistencies(g) == []
    ex = "https://romandtse07.github.io/f1data/ontology/test#"
    assert (URIRef(ex + "fine"), F1.penalises, URIRef(ex + "team")) in closure(g)


@pytest.mark.parametrize("bad", [
    "ex:fine f1:penalisesPerson ex:team .",      # a team is no person
    "ex:fine f1:penalisesEntry ex:entry .",      # one penalty, two parties
    "ex:fine a f1:PenaltyPoints .",              # two types of penalty at once
])
def test_wrongly_placed_penalties_are_flagged(bad):
    g = load(CORE)
    g.parse(data=PENALTIES + bad, format="turtle")
    assert any("Disjoint" in m for m in inconsistencies(g)), bad
