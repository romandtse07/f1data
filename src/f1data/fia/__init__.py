"""FIA (fia.com) documents, kept in the lake as files, not tables: regulations and season documents.

Each kind of document gets its own folder under the source:
- fia/regulations/year=YYYY/<file>: season regulations
- fia/documents/year=YYYY/event=<event>/<file>: stewards' decisions, notes and the like, by event

Every request to fia.com goes through f1data.fia.client.
"""

# Name of this source in the lake (root folder). No BigQuery dataset: the files are PDFs.
SOURCE = "fia"
