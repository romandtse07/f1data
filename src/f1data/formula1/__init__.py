"""Formula1.com: the sport's own race reports, kept in the lake as published, and what is read from them.

- formula1/race_reports/year=YYYY/<race>.html: the article page, saved once (f1data.formula1.race_reports)
- formula1/retirements/year=YYYY/<race>.parquet: who retired and why, bronze.formula1__retirements
  (f1data.formula1.retirements)

<race> is the race's name in Formula1.com's URLs: china, emiliaromagna, united-arab-emirates.
Every request to formula1.com goes through f1data.formula1.client.
"""

# Name of this source in the lake (root folder) and in BigQuery (bronze.formula1__<endpoint>).
SOURCE = "formula1"
# The saved article pages: files, not a table.
REPORTS_FOLDER = "race_reports"
# f1data.formula1.retirements' table.
RETIREMENTS_ENDPOINT = "retirements"
