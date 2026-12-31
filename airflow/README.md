# Airflow

The Astro project that runs the pipelines. The DAGs only orchestrate: APIs, schemas and the lake's layout are in `src/f1data`, mounted into the containers by `docker-compose.override.yml`.

- `dags/f1/<source>/`: the DAGs, one folder per source; `bigquery_external_tables.py`, which covers every source, sits above them.
- `include/`: what the DAGs share (lake and BigQuery access, lineage declarations, retries, the fia.com guards).
- `pools.json`: the pools the tasks run in.
- `sync-airflow-env.ps1`: writes `.env` from the tofu outputs.
- `Dockerfile`, `requirements.txt`, `packages.txt`: the image. A change to one, or to the compose override, needs a restart.

## Running it locally

Only from the main checkout: a stack started in a worktree is a separate, empty one. It needs Docker, the Astro CLI and the host's gcloud login (`gcloud auth application-default login`). From this folder:

```powershell
.\sync-airflow-env.ps1   # the first time, and after an infra change
astro dev start
```

The UI is at `http://localhost:8080`. The stack is five containers: the metadata database (Postgres), scheduler, DAG processor, API server and triggerer.

## How the DAGs run

The DAGs run in the pools named in the tracked `pools.json` (`openf1`, `fia`, `vertex`), and a task in a pool that doesn't exist is never scheduled. On any stack that lacks one of them (a fresh stack, or one older than a new pool), import the file: `astro dev run pools import /usr/local/airflow/pools.json`. The import creates the pools it names and sets their slots (and descriptions) to the file's values, overwriting whatever the stack had for those pools; pools it doesn't name are left alone. The image copies the project folder, so the file is there once the image is built with it.

Every fia.com task in both FIA DAGs waits one shared pace before its request: f1data.fia.client.REQUEST_INTERVAL_S, or the Airflow Variable `fia_request_interval_s` (seconds) when it's set. Change the pace there, not in a DAG.

When fia.com refuses a request, or answers in a way that may mean it is (anything but a 2xx, 404 or 410, or a page or file that isn't what was asked for), the FIA DAGs record it in the Airflow Variable `fia_refused_at` (when, which URL, which status, why). While it's set, every fia.com task in both FIA DAGs fails before it waits or requests, in every run. Nothing clears it on its own: once the block has lifted, delete it by hand (Admin > Variables, or `astro dev run variables delete fia_refused_at`), then run the DAG again.

Airflow's GCP hooks name no identity: they use the `google_cloud_default` connection, which finds credentials the standard way (Application Default Credentials), as Google recommends. Locally those are the host's gcloud login, and the connection that `sync-airflow-env.ps1` writes into `.env` carries an `impersonation_chain` extra, so every hook acts as the Airflow service account (tofu output `airflow_sa_email`) and a local run has only its permissions. A stack running on a GCP VM attached to that service account leaves the extra out. There are no key files anywhere.

Every task declares the tables and source API endpoints it reads and writes: `**declare(...)` in its `@task`, from `include/lineage.py`. OpenMetadata's Airflow connector reads those from the serialized DAGs and draws the lineage (`openmetadata/README.md`), so a task that starts reading or writing something new updates its declaration in the same change; `tests/test_lineage_declarations.py` checks every DAG declares what it writes and that the names exist. A task's `checks` are what it only looks at to decide what to do (its own outputs so far): declared, but they draw no edge. At run time every task that goes through `include/gcloud_lake.py`, `gcloud_bronze.py` or `gcloud_external_tables.py` also reports the lake and bronze tables it really touches, and a table its declaration lacks is logged as a warning. The OpenLineage provider emits the same reports as the task's inputs and outputs; the Dockerfile's transport (`include/openlineage_transport.py`) appends each event as a JSON line to a file in the container that runs the task (the scheduler's, locally), at the transport's `log_file_path`, for debugging; nothing sends them anywhere. Where `F1DATA_UNATTENDED` is set (the VM) it drops them, so nothing grows there unread. Changing the OpenLineage settings means rebuilding the image (`astro dev restart`).

## The cloud VM

A second stack runs on a GCE VM (`infra/terraform/airflow-vm.tf`), so DAGs can run unattended with the laptop off. It's the same five containers, built from a checkout of `main` that pulls itself every few minutes (a merge is a deploy; DAG and `src/` changes are live at once, image or compose changes restart the stack). Its hooks run as the VM's own service account; its `.env` is written by the startup script (`infra/terraform/airflow-vm/startup.sh`), not `sync-airflow-env.ps1`, and sets `F1DATA_UNATTENDED`, which turns on the schedules only the VM runs (the FIA documents walk). Development and branch tests stay on the local stack; don't run the same DAG on both at once.

- **Reach it:** only through IAP SSH; the network lets nothing else in. For the UI, forward a port and open `http://localhost:8081` (8081, so it doesn't clash with a local stack): `gcloud compute ssh airflow "--zone=<zone>" "--tunnel-through-iap" -- -N -L 8081:localhost:8080`. Without `-- -N -L ...` it's a shell.
- **On the VM:** `f1data-astro <command>` is `astro dev <command>` for this stack (e.g. `sudo f1data-astro logs -s scheduler`); the startup script's output is in `journalctl -u google-startup-scripts`, the pulls' in `journalctl -u f1data-pull`.
- **Start and stop it** by hand: `gcloud compute instances start airflow "--zone=<zone>"` (or `stop`; name and zone are the tofu output `airflow_vm`). Tofu never starts or stops it. Pause the DAGs or wait for runs to end before stopping, or the running task is killed. The disk (and with it the Airflow database) is kept while stopped and snapshotted daily.

### The FIA documents walk

On the VM, `fia_documents_download` runs on its own every `SCHEDULE` (see the DAG) and walks the events of the seasons in `include/fia_walk.SEASONS`, one event at a time in the season page's dropdown order, at most `MAX_FILES` documents a run. Its place is the Variable `fia_documents_walk`; delete it to start over. When it has been through every event it starts again, so new documents keep arriving until the VM is stopped. To walk an older season, add its season page URL to `SEASONS` (the season dropdown on fia.com links them) and merge.

### Checking on the VM

Read-only, so it needs no lease and changes nothing; anyone can run it any time. From the repo root (name and zone: tofu output `airflow_vm`):

```powershell
gcloud compute instances describe airflow "--zone=<zone>" "--format=value(status)"
gcloud compute ssh airflow "--zone=<zone>" "--tunnel-through-iap" "--command=sudo bash /opt/f1data/infra/terraform/airflow-vm/status.sh"
```

The first says whether the VM is running (`TERMINATED` means stopped; stop at that, it's on purpose). The second prints, from `infra/terraform/airflow-vm/status.sh`: the commit the VM runs and its last pull, the containers, import errors, `fia_refused_at`, the walk's place, whether the DAG is paused, its latest runs, the FIA documents in the lake by season, and disk use. What to do with what it shows:

- **`fia_refused_at` set:** fia.com refused (often a 429). Every FIA task is already stopped, so nothing else gets sent. Report its value to the user and leave it: don't delete it or rerun anything. Clearing it, waiting, or stopping the VM (a restart gets a new IP) is the user's call.
- **Failed runs with `fia_refused_at` not set:** some other error. Read the failed task's log in the UI, or on the VM under `/usr/local/airflow/logs/dag_id=fia_documents_download/` in the scheduler container (`sudo docker exec -it $(sudo docker ps -qf name=scheduler) bash`), and report it.
- **The commit isn't `main`'s latest, or the last pull failed:** `journalctl -u f1data-pull` on the VM says why.
- **Containers down, or import errors:** report them; restarting the stack (`sudo f1data-astro start`) waits for the user.
- **Progress:** the season counts going up between two checks, with the walk's event moving along. A season with no event left to download only rises when the FIA publishes something new.
