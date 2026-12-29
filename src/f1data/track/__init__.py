"""What we compute about the track, mostly from OpenF1 positions: centerlines, segments, crossings, drawn layouts.

A source of its own, next to the ones we fetch: MultiViewer's layouts (f1data.multiviewer) are its input.
"""

# Name of this source in the lake (root folder) and in BigQuery (bronze.track__<endpoint>).
SOURCE = "track"
