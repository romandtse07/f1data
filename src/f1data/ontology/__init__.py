"""The F1 ontology (core.ttl) and its table mappings (mappings.ttl), with OWL RL reasoning.

core.ttl is the source of truth, in OWL 2 DL so OpenMetadata can load it; reasoning runs
here, with owlrl, since OpenMetadata doesn't reason:

    graph = load(CORE, instances_path)
    problems = inconsistencies(graph)    # [] when consistent

OWL RL is sound but incomplete for OWL 2 DL: it catches disjointness clashes, members of
owl:Nothing, sameAs against differentFrom/AllDifferent (e.g. a functional property given two
distinct named individuals), but skips what needs DL reasoning (someValuesFrom on the right).
"""
from pathlib import Path

import owlrl
from rdflib import OWL, RDF, Graph, Namespace

HERE = Path(__file__).parent
CORE = HERE / "core.ttl"
MAPPINGS = HERE / "mappings.ttl"

F1 = Namespace("https://example.org/f1/core#")
MAP = Namespace("https://example.org/f1/mapping#")
# Where owlrl writes the inconsistencies it finds.
_ERR = Namespace("http://www.daml.org/2002/03/agents/agent-ont#")


def load(*paths: Path | str) -> Graph:
    """One graph of the given Turtle files; the core alone when none are given."""
    graph = Graph()
    graph.bind("f1", F1)
    for path in paths or (CORE,):
        graph.parse(path, format="turtle")
    return graph


def closure(graph: Graph) -> Graph:
    """A copy of the graph with its OWL RL entailments (and owlrl's error nodes) added."""
    expanded = Graph()
    for prefix, ns in graph.namespaces():
        expanded.bind(prefix, ns)
    for triple in graph:
        expanded.add(triple)
    owlrl.DeductiveClosure(owlrl.OWLRL_Semantics, axiomatic_triples=False,
                           datatype_axioms=False).expand(expanded)
    return expanded


def inconsistencies(graph: Graph) -> list[str]:
    """What makes the graph inconsistent under OWL RL, one message each, sorted; [] if nothing."""
    expanded = closure(graph)
    found = {str(msg) for node in expanded.subjects(RDF.type, _ERR.ErrorMessage)
             for msg in expanded.objects(node, _ERR.error)}
    found.update(f"{x} is a member of owl:Nothing" for x in expanded.subjects(RDF.type, OWL.Nothing))
    return sorted(found)

