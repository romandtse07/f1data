"""FIA (fia.com) documents, kept in the lake as files, not tables: regulations now, race documents maybe later.

Each kind of document gets its own folder under the source:
- fia/regulations/year=YYYY/<file>: season regulations
- race documents (not built yet) are to be split by race: fia/race_documents/year=YYYY/<race>/<file>
"""

# Name of this source in the lake (root folder). No BigQuery dataset: the files are PDFs.
SOURCE = "fia"
