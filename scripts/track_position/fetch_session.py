"""Download what the track_position scripts read, for one meeting, into a folder.

    python scripts/track_position/fetch_session.py DATA_DIR YEAR MEETING_KEY SESSION_KEY [SESSION_KEY ...]

Writes DATA_DIR/laps.parquet, centerline.csv, and location_<sk>.parquet and car_data_<sk>.parquet
per session, from the raw bucket and bronze_multiviewer.track_centerline. Project and bucket
come from airflow/.env in the main checkout (AIRFLOW_VAR_GCP_PROJECT, AIRFLOW_VAR_RAW_BUCKET),
so run sync-airflow-env.ps1 first. Uses the host's gcloud and bq.
"""
import shutil
import subprocess
import sys
from pathlib import Path


def env_vars() -> dict:
    # A worktree has no airflow/.env (gitignored): fall back to the main checkout's.
    here = Path(__file__).resolve()
    for root in here.parents:
        env = root / "airflow" / ".env"
        if env.exists():
            return dict(line.split("=", 1) for line in env.read_text().splitlines() if "=" in line)
    raise SystemExit("no airflow/.env found: run sync-airflow-env.ps1 in the main checkout")


def run(*args: str, stdout=None) -> None:
    exe = shutil.which(args[0])
    if exe is None:
        raise SystemExit(f"{args[0]} not on PATH")
    subprocess.run([exe, *args[1:]], check=True, stdout=stdout)


def main(out: str, year: str, meeting_key: str, *session_keys: str) -> None:
    env = env_vars()
    project, bucket = env["AIRFLOW_VAR_GCP_PROJECT"], env["AIRFLOW_VAR_RAW_BUCKET"]
    location = env.get("AIRFLOW_VAR_BRONZE_LOCATION", "us-central1")
    d = Path(out)
    d.mkdir(parents=True, exist_ok=True)
    lake = f"gs://{bucket}/openf1"
    run("gcloud", "storage", "cp", f"{lake}/laps/year={year}/meeting_key={meeting_key}/part-0.parquet",
        str(d / "laps.parquet"))
    for sk in session_keys:
        for endpoint in ("location", "car_data"):
            run("gcloud", "storage", "cp", f"{lake}/{endpoint}/year={year}/session_key={sk}/part-0.parquet",
                str(d / f"{endpoint}_{sk}.parquet"))
    sql = (f"SELECT point, s_m, x_m, y_m, heading_rad, lap_length_m "
           f"FROM `{project}.bronze_multiviewer.track_centerline` WHERE meeting_key = {int(meeting_key)} ORDER BY point")
    with open(d / "centerline.csv", "w") as f:
        run("bq", "--quiet", f"--location={location}", "query", "--use_legacy_sql=false", "--format=csv",
            "--max_rows=100000", sql, stdout=f)


if __name__ == "__main__":
    if len(sys.argv) < 5:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
