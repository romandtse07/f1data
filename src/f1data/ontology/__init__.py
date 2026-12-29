"""The F1 ontology (core.ttl) and its table mappings (mappings.ttl), with OWL RL reasoning.

core.ttl is the source of truth, in OWL 2 DL so OpenMetadata can load it; reasoning runs
here, with owlrl, since OpenMetadata doesn't reason:

    graph = load(CORE, instances_path)
    problems = inconsistencies(graph)    # [] when consistent

OWL RL is sound but incomplete for OWL 2 DL: it catches disjointness clashes, members of
owl:Nothing and sameAs against differentFrom/AllDifferent, but skips what needs DL reasoning
(someValuesFrom on the right). Three more checks fill gaps owlrl leaves:
- a functional datatype property with two distinct values on one subject (owlrl just makes
  the literals sameAs);
- a datatype property value whose datatype isn't its rdfs:range or derived from it ("five"
  on an xsd:integer range, or xsd:float on xsd:double), or whose lexical form is ill-typed.
- a member of a union (f1:PenalisedParty) whose types are disjoint from every class in it.
owl:hasKey is applied by closure() itself (see there).
A functional object property with two values only clashes when the instance data says the
two differ (owl:AllDifferent or owl:differentFrom, as for the tyre compounds); without that,
OWL takes them to be one individual under two names.
"""
from pathlib import Path

import owlrl
from rdflib import OWL, RDF, RDFS, XSD, Graph, Literal, Namespace, URIRef

HERE = Path(__file__).parent
CORE = HERE / "core.ttl"
MAPPINGS = HERE / "mappings.ttl"

# What the .ttl files' relative IRIs resolve against, and the only place the address is written: the
# repo's GitHub Pages, where nothing is published yet. A constant, not a setting: IRIs are the
# terms' identity, so changing it renames every term for whoever already loaded them.
ONTOLOGY_BASE = "https://romandtse07.github.io/f1data/ontology/"
F1 = Namespace(ONTOLOGY_BASE + "core#")
MAP = Namespace(ONTOLOGY_BASE + "mapping#")
ASSET = Namespace(ONTOLOGY_BASE + "asset/")
CODE = Namespace(ONTOLOGY_BASE + "code/")
# Where owlrl writes the inconsistencies it finds.
_ERR = Namespace("http://www.daml.org/2002/03/agents/agent-ont#")
# Each XSD datatype's base type, so a value of a derived type fits a range of its ancestor.
_BASE = {
    XSD.integer: XSD.decimal,
    XSD.nonPositiveInteger: XSD.integer, XSD.negativeInteger: XSD.nonPositiveInteger,
    XSD.long: XSD.integer, XSD.int: XSD.long, XSD.short: XSD.int, XSD.byte: XSD.short,
    XSD.nonNegativeInteger: XSD.integer, XSD.positiveInteger: XSD.nonNegativeInteger,
    XSD.unsignedLong: XSD.nonNegativeInteger, XSD.unsignedInt: XSD.unsignedLong,
    XSD.unsignedShort: XSD.unsignedInt, XSD.unsignedByte: XSD.unsignedShort,
    XSD.normalizedString: XSD.string, XSD.token: XSD.normalizedString,
    XSD.language: XSD.token, XSD.Name: XSD.token, XSD.NMTOKEN: XSD.token, XSD.NCName: XSD.Name,
    XSD.dateTimeStamp: XSD.dateTime,
}


def load(*paths: Path | str) -> Graph:
    """One graph of the given Turtle files; the core alone when none are given.

    Relative IRIs in them resolve against ONTOLOGY_BASE.
    """
    graph = Graph()
    graph.bind("f1", F1)
    for path in paths or (CORE,):
        graph.parse(path, format="turtle", publicID=ONTOLOGY_BASE)
    return graph


def export(directory: Path | str) -> list[Path]:
    """Write core.ttl and mappings.ttl into a directory with absolute IRIs, for tools such as OpenMetadata.

    The files here hold relative IRIs, which another tool would resolve against wherever it read them.
    """
    directory = Path(directory)
    if directory.resolve() == HERE.resolve():
        raise ValueError("exporting here would overwrite the ontology's own files")
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for source in (CORE, MAPPINGS):
        target = directory / source.name
        load(source).serialize(target, format="turtle", encoding="utf-8")
        written.append(target)
    return written


def closure(graph: Graph) -> Graph:
    """A copy of the graph with its OWL RL entailments (and owlrl's error nodes) added.

    owl:hasKey is applied here, not by owlrl, whose prp-key skips the key's last property
    (owlrl 7.6): keys are taken out before owlrl runs and merged by _key_matches, rerunning
    owlrl on each new owl:sameAs until nothing changes.
    """
    keys = [(cls, list(graph.items(key))) for cls, key in graph.subject_objects(OWL.hasKey)]
    expanded = Graph()
    for prefix, ns in graph.namespaces():
        expanded.bind(prefix, ns)
    for triple in graph:
        if triple[1] != OWL.hasKey:
            expanded.add(triple)
    while True:
        owlrl.DeductiveClosure(owlrl.OWLRL_Semantics, axiomatic_triples=False,
                               datatype_axioms=False).expand(expanded)
        new = [t for t in _key_matches(expanded, keys) if t not in expanded]
        if not new:
            return expanded
        for triple in new:
            expanded.add(triple)


def _key_matches(graph: Graph, keys) -> list:
    """owl:sameAs between named members of a keyed class that share a value of every key property."""
    found = []
    for cls, props in keys:
        by_key: dict = {}
        for x in set(graph.subjects(RDF.type, cls)):
            if not isinstance(x, URIRef):
                continue
            combos = [()]
            for prop in props:
                combos = [c + (_value_key(v),) for c in combos for v in graph.objects(x, prop)]
            for combo in combos:
                by_key.setdefault(combo, set()).add(x)
        for members in by_key.values():
            first, *rest = sorted(members)
            found.extend((first, OWL.sameAs, other) for other in rest)
    return found


def inconsistencies(graph: Graph) -> list[str]:
    """What makes the graph inconsistent under OWL RL, one message each, sorted; [] if nothing."""
    expanded = closure(graph)
    found = {str(msg) for node in expanded.subjects(RDF.type, _ERR.ErrorMessage)
             for msg in expanded.objects(node, _ERR.error)}
    found.update(f"{x} is a member of owl:Nothing" for x in expanded.subjects(RDF.type, OWL.Nothing))
    found.update(_functional_data_clashes(expanded))
    found.update(_data_range_clashes(expanded))
    found.update(_union_clashes(expanded))
    return sorted(found)


def _value_key(value):
    """What two literals share when they are the same value (5 and 5.0 are; "5" and 5 aren't)."""
    if isinstance(value, Literal) and not value.ill_typed and value.value is not None:
        return value.datatype in (None, XSD.string), value.value
    return value


def _functional_data_clashes(graph: Graph) -> list[str]:
    found = []
    for prop in set(graph.subjects(RDF.type, OWL.FunctionalProperty)):
        if (prop, RDF.type, OWL.DatatypeProperty) not in graph:
            continue
        values: dict = {}
        for subject, value in graph.subject_objects(prop):
            values.setdefault(subject, {})[_value_key(value)] = value
        for subject, distinct in values.items():
            if len(distinct) > 1:
                shown = ", ".join(sorted(str(v) for v in distinct.values()))
                found.append(f"Functional property {prop} has {len(distinct)} values on {subject}: {shown}")
    return found


def _union_clashes(graph: Graph) -> list[str]:
    """Members of an owl:unionOf that can be in none of its classes; one merely untyped is no clash."""
    disjoint: dict = {}
    for a, b in graph.subject_objects(OWL.disjointWith):
        disjoint.setdefault(a, set()).add(b)
        disjoint.setdefault(b, set()).add(a)
    for node in graph.subjects(RDF.type, OWL.AllDisjointClasses):
        for members in graph.objects(node, OWL.members):
            classes = set(graph.items(members))
            for cls in classes:
                disjoint.setdefault(cls, set()).update(classes - {cls})
    found = []
    for union, members in graph.subject_objects(OWL.unionOf):
        parts = list(graph.items(members))
        # What rules each part out: anything disjoint from it or from a class above it.
        excluded = [set().union(*(disjoint.get(c, ()) for c in {part, *graph.objects(part, RDFS.subClassOf)}))
                    for part in parts]
        for x in graph.subjects(RDF.type, union):
            types = set(graph.objects(x, RDF.type))
            if all(types & out for out in excluded):
                found.append(f"Disjoint classes: {x} must be one of {', '.join(sorted(parts))}, but its types rule all out")
    return found


def _datatype(value: Literal):
    if value.datatype is not None:
        return value.datatype
    return RDF.langString if value.language else XSD.string


def _fits(datatype, range_) -> bool:
    while datatype is not None:
        if datatype == range_:
            return True
        datatype = _BASE.get(datatype)
    return False


def _data_range_clashes(graph: Graph) -> list[str]:
    found = []
    for prop in set(graph.subjects(RDF.type, OWL.DatatypeProperty)):
        ranges = [r for r in graph.objects(prop, RDFS.range) if r != RDFS.Literal]
        for subject, value in graph.subject_objects(prop):
            if not isinstance(value, Literal):
                found.append(f"Datatype property {prop} on {subject} has a non-literal value {value}")
            elif value.ill_typed:
                found.append(f"Ill-typed value {value!r} of {prop} on {subject}")
            else:
                found.extend(f"Value {value!r} of {prop} on {subject} is not of its range {r}"
                             for r in ranges if not _fits(_datatype(value), r))
    return found

