"""FIA (fia.com) documents, kept in the lake as files as published, and tables read from them.

Each kind of document gets its own folder under the source:
- fia/regulations/year=YYYY/<file>: season regulations
- fia/documents/year=YYYY/event=<event>/<file>: stewards' decisions, notes and the like, by event

Tables read from them sit beside, as Parquet with an external table, bronze.fia__<endpoint>:
- fia/regulation_provisions/year=YYYY/<file>.parquet: f1data.fia.articles
- fia/document_index/year=YYYY/part-0.parquet: f1data.fia.document_index (the documents, classified)
- fia/decisions/year=YYYY/<file>.parquet: f1data.fia.decisions (what each stewards' decision decided)

Every request to fia.com goes through f1data.fia.client.
"""

# Name of this source in the lake (root folder) and in BigQuery (bronze.fia__<endpoint>).
SOURCE = "fia"
# f1data.fia.articles' table. Named here so code that only lists tables needn't import the PDF reader.
PROVISIONS_ENDPOINT = "regulation_provisions"
# f1data.fia.document_index's table.
DOCUMENT_INDEX_ENDPOINT = "document_index"
# f1data.fia.decisions' table.
DECISIONS_ENDPOINT = "decisions"
