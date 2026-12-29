---
name: update-ontology
description: Keep the F1 ontology (src/f1data/ontology) in step with the project. Use when adding, renaming, removing or redefining a table, column, dbt model, seed, code or category, when a table starts or stops reading a source, or when an ontology test fails.
---

# Update the ontology

`core.ttl` says what things in F1 are. `mappings.ttl` says which tables, columns and codes hold
them; its header has the conventions. Read that header first. Update both in the same PR as the
change they describe.

## What to change

| Change | In `mappings.ttl` |
|---|---|
| New table, model or seed | An entry with `map:status "draft"` and either `map:rowIs` a class or `map:noClass` and why |
| Renamed or removed table or column | Rename or remove its entry, its columns and every `map:builtFrom` naming it |
| New column | An entry if it names a thing (`map:identifies`), holds a core property (`map:holds`) or takes codes (`map:codesFrom`); otherwise nothing. Always one if a table it reads maps that name |
| New code | An entry with `map:means` a core term or `map:noClass` and why |
| New closed set of codes | A `map:Vocabulary`, `map:codesFrom` on the columns that use it, and its codes in `tests/ontology/test_vocabularies.py` |
| A table's sources change | `map:builtFrom`, if the source matters to what the rows mean |
| Same name, new meaning | The entry's class or property, and its note. No test can notice this one |

Touch `core.ttl` only when the project has something new to say about F1, not for a new table or a
value of our own models. A class needs a label, a comment and its place in the disjointness lists;
a property, a domain and a range. Prefer `map:noClass` to a class nothing else would use.

## Rules

- Look at the schema, the SQL and a description of the data before choosing a class. If a row
  fits two, say what you chose in a `map:note`.
- Entries you write or change are `draft`, even if they were `reviewed`. Only the user marks one `reviewed`.
- Renaming a core term changes its identity for whoever loaded it: ask first. Never change `ONTOLOGY_BASE`.
- Don't quote a value that can change in a note; name the constant.

## Check

    .venv\Scripts\python -m pytest tests/ontology

- `test_tables.py`: every table has an entry, mapped columns exist and stay mapped in the models that pass them on, bronze types fit, sources are real inputs.
- `test_vocabularies.py`: every code has a meaning.
- `test_ontology.py`: the core is consistent and the mappings follow the conventions.

They don't check that a class is the right one, the types of silver columns, or that a computed
bronze table still reads what `map:builtFrom` says (only that the source exists). Check those by hand.

A test that needs a new exception usually means a missing entry: fix the mapping, not the test.
