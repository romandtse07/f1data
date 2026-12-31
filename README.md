# f1data

Formula 1 data, from public sources to tables ready for reports: timing and telemetry, results back to the first seasons, FIA documents and race reports.

Airflow pulls each source into Parquet and source files in a GCS bucket (the lake). BigQuery reads the Parquet in place as `bronze`, and dbt builds `silver` (models by domain) and `gold` (a star schema for Power BI) from it.

## Sources
- [OpenF1](https://openf1.org): sessions, laps, positions, telemetry, race control
- [Jolpica](https://github.com/jolpica/jolpica-f1): historical results and qualifying
- MultiViewer: track layouts
- FIA: event documents and regulations
- formula1.com: race reports

## Where things are
| Folder | What's in it |
|---|---|
| `src/f1data/` | The Python package: a subpackage per source, `track` (what we compute about the track), `strategy` (tyre and pit stop models), and the lake's layout and schemas. No Airflow in it. |
| [`airflow/`](airflow/README.md) | The Astro project: DAGs that run the package and load the lake |
| [`dbt/`](dbt/README.md) | SQL models and their tests; [`BI.md`](dbt/BI.md) is how to use `gold` in Power BI |
| [`infra/`](infra/README.md) | GCP resources in OpenTofu |
| [`openmetadata/`](openmetadata/README.md) | A local data catalog with lineage, and the scripts that fill it |
| [`research/`](research/README.md) | Investigations run by hand, with their findings, e.g. [how accurate track positions are](research/track_position/position.md) |
| `tests/` | Unit tests; no network needed |

## Setup
Developed on Windows. From the repo root:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m pytest
```

dbt and OpenMetadata each have their own venv, described in their READMEs. Anything that touches GCP uses your gcloud login (`gcloud auth application-default login`); there are no key files.

[`CLAUDE.md`](CLAUDE.md) has the working rules: where code goes, shared resources and their limits, and how branches are tested.
