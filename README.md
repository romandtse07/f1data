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
winget install astral-sh.uv   # once; then open a new terminal
uv sync                       # builds .venv from uv.lock; again after pulling a change to it
uv run python -m pytest
```

[uv](https://docs.astral.sh/uv/) manages the environment: `pyproject.toml` lists what we need, `uv.lock` the exact versions. `uv add <package>` adds a dependency (`--group research` and the like for one the package itself doesn't need), and `uv lock --upgrade` moves everything to newer versions. Commit both files.

dbt and OpenMetadata each have their own venv, described in their READMEs. Anything that touches GCP uses your gcloud login (`gcloud auth application-default login`); there are no key files.

[`CLAUDE.md`](CLAUDE.md) has the working rules: where code goes, shared resources and their limits, and how branches are tested.
