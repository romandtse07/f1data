# OpenMetadata

A self-hosted OpenMetadata catalog of the lake bucket, the `bronze`, `silver` and `gold` datasets
(`bronze.<source>__<endpoint>`, `silver.<domain>__<model>`, `gold.dim_*` and `gold.fact_*`), the dbt project, the source APIs and
the Airflow DAGs, with lineage from each source API through the DAGs and dbt. It runs on demand
from this folder: server, PostgreSQL, OpenSearch and Fuseki (the RDF store, beta, on). Ingestion
runs from the host in its own venv, `.venv-om`, except the Airflow connector, which runs in the
`ingestion/` image; nothing in the stack schedules it.

The versions are pinned in `docker-compose.yml` (server image, Fuseki image) and
`requirements-om.txt` (the ingestion CLI); the server and the CLI move together. The Fuseki tag
is the one the server release pins (its `FusekiTestImage.DEFAULT_IMAGE`).

## Memory and disk

Every container has a memory limit (`mem_limit` in `docker-compose.yml`) and a small heap, so the
stack fits next to the local Astro stack in Docker's memory. Together they come to about 4 GB at
their limits (server, OpenSearch, Fuseki, PostgreSQL; 2026-12), and less in use with a catalog this size;
the one-off migration container runs and exits before the server starts. Heaps can be raised in
`.env` (`.env.example` lists them).

On disk, the images take about 4 GB unpacked (OpenSearch is half of it; 2026-12) and the named volumes
start small: tens of MB of metadata, plus Fuseki's datasets, which grow with every ingestion
and are compacted on a schedule. Fuseki refuses writes when its volume is nearly full, so keep
free space on the drive Docker's disk lives on.

## First start

Once, before the first `up`:

1. `cp .env.example .env` and fill in the passwords and `OM_FERNET_KEY` (`openssl rand -base64 32`).
   `OM_BOT_JWT` stays empty until the server is up.
2. Make the server's own JWT signing key in `keys/` (gitignored), so tokens aren't signed with
   the key baked into the public image. With `openssl` (Git Bash has it), from this folder:

   ```bash
   mkdir -p keys
   openssl genrsa -out keys/private_key.pem 2048
   openssl pkcs8 -topk8 -inform PEM -outform DER -in keys/private_key.pem -out keys/private_key.der -nocrypt
   openssl rsa -in keys/private_key.pem -pubout -outform DER -out keys/public_key.der
   ```

   Set `OM_JWT_KEY_ID` in `.env` to any unique string. Replacing the key later invalidates every
   token, the bot's included: regenerate it afterwards.

## Start and stop

From this folder:

```powershell
docker compose up -d      # first time: pulls the images, migrates the database
docker compose ps         # wait for openmetadata-server to be healthy
docker compose stop       # keeps the data
docker compose down       # removes the containers, keeps the volumes
```

The compose project is `f1data-openmetadata` (`name:` in the file), so it never mixes with
Astro's containers, networks or volumes. Ports bind to localhost only (`OM_BIND`): the UI and
API on 8585, the admin port on 8586, Fuseki on 3030. By default nothing restarts when Docker
does; `OM_RESTART=unless-stopped` is for a VM.

## First login and the bot

`bootstrap.py` does the admin setup through the API, so nothing needs clicking through. On a
fresh database, once the server answers:

```powershell
..\.venv\Scripts\python bootstrap.py "--first-login"
```

It replaces OpenMetadata's default admin password (login `admin@open-metadata.org`) with one you
type, which lives only in OpenMetadata's database, never in `.env`. Then, and on any later run
without `--first-login` (it asks for the admin password), it writes the bot's token (a JWT signed
by the key in `keys/`) into `.env` as `OM_BOT_JWT`, generating one without expiry if the bot has
none or its own expires within a day. It's the only credential the workflows hold (`.env` also has those of `suggestions.py`, below). Self sign-up
is off. It also switches on approval for changed descriptions (next section) and has agents
search gold first ("From Claude Code (MCP)").

Rerunning it changes nothing that is already in place.

## Changing descriptions

Anyone who can log in can suggest a better description of a table, column or metric, in the UI or through the
`find-f1-data` skill. dbt keeps the descriptions, so a suggestion is approved by merging it there: the
`review-suggestions` skill checks the open ones, puts them in a pull request, and once that is merged publishes them
and answers the person who asked.

- **Held until then.** A workflow (`approval_workflow` in `bootstrap.py`) holds every person's change for the team
  `wording_approvers`; nobody approves their own. The ingestion bot isn't held. Without the workflow, any user's
  change is published at once.
- **The reviewer.** `bootstrap.py` makes an account without admin rights, `wording-reviewer`, puts it in the team and
  writes its token into `.env` as `OM_REVIEWER_JWT`. `suggestions.py` lists, comments, approves and rejects with it, and
  approves only text that is on `origin/main` word for word. It isn't a bot, as OpenMetadata doesn't show bots
  what other people suggest (2.1.2).
- **The admin** is in the team too, for when that doesn't work. Approving by hand publishes text dbt doesn't have, and the
  next refresh puts dbt's back. `approved_wording.py` lists such text and saves the list in `generated/` (gitignored);
  `refresh.py` runs it before it changes any table. To tell it from merged wording that dbt has improved since, it
  compares with `generated/dbt_descriptions.json`, which each refresh writes; without that file, check the yml's git
  history.
- **Others** can be added to the team in OpenMetadata, and rerunning the script keeps them; they should be people who can
  change dbt. Never leave it empty: OpenMetadata then publishes every change unapproved. `refresh.py` warns about it.
- **One change at a time per table.** When a table changes while a suggestion on it is open, by a refresh or another
  approval, it can't be approved any more and has to be sent again (2.1.2). Decide open ones before a refresh.
- **Requests.** What isn't there yet, such as a column or a source, can be asked for with `suggestions.py request`: an
  OpenMetadata task, on the table or metric it is about if there is one. `suggestions.py` lists them after the
  suggestions. Nothing in them is applied: approved means built, rejected means declined, and the comment says more. They
  are filed by a second account without admin rights, `suggestion-box` (`OM_REQUESTER_JWT`), as nobody can approve
  their own. The website has no form for a general request, but its description form can carry one (next point).
- **The website's description form** sends a task instead of a held change. Assigned to `wording_approvers`, it is
  listed and approved like any suggestion, once its text is in dbt. When it was reworded, or was a general request,
  `suggestions.py cancel` ends it with a comment saying what came of it.
- Other changes to columns, such as tags, are held too: OpenMetadata holds the columns as one field.

## From Claude Code (MCP)

`.mcp.json` at the repo root points Claude Code at the server's own MCP endpoint: this machine's by
default, another with `OM_MCP_URL` set before Claude Code starts. There is no token to set: run `/mcp`,
pick `openmetadata` and log in in the browser. Whatever that user may change, an agent can change
too, so use one without admin rights, and never the ingestion bot's token. With the server stopped the
tools are just missing.

Look things up there; change them here. Descriptions, codes and metrics live in the repo, and the next
ingestion can overwrite what is edited in the catalog. The `find-f1-data` skill does the looking up.

Agents' searches start with the gold tables and the metrics, the cleaned-up part: `bootstrap.py` makes a persona,
`f1data_reader`, everyone's default, and the MCP tools search within its rules first (`gold_first_persona`). Every
run sets its rules and prompt back to the script's; who has it, and whether it's the default, stay as set in OpenMetadata. It's a preference, not a permission: an agent searches everything with
`ignorePersonaScope`, which it needs for silver, and for columns, as a persona can't hold those (2.1.2). The
UI's own search isn't narrowed.

## .venv-om

The ingestion CLI has its own venv, like `.venv-dbt`. From the repo root:

```powershell
.venv\Scripts\python -m venv .venv-om
.venv-om\Scripts\python -m pip install -r openmetadata\requirements-om.txt
```

The scripts here (`refresh.py`, `register_apis.py`, `write_lake_manifest.py`, `bootstrap.py`, `approved_wording.py`,
`suggestions.py`) use
only `f1data` and the standard library, and run with the main `.venv`.

## Lineage

Declared in the DAGs, not reported by runs: each task's decorator lists what it reads and writes
(`declare` in `airflow/include/lineage.py`), and the Airflow connector reads those from the
serialized DAGs and draws source API endpoint -> lake table -> bronze table edges, each through its
DAG. dbt's ingestion adds bronze -> silver -> gold. Nothing has to run for an edge to exist, skipped paths
and the FIA downloads included. While a task runs, the tables it really touches are checked against
its declaration, and one it didn't declare is logged as a warning in the task log: that's the sign a
declaration needs updating. `tests/test_lineage_declarations.py` holds the graph to the edges we
rely on (where each lake table comes from, what the track tables are built from).

## Ingestion

Everything below in one command, in order, from the repo root with the local Airflow stack up:

```powershell
.venv\Scripts\python openmetadata\refresh.py "--dry-run"
.venv\Scripts\python openmetadata\refresh.py
```

It reads `.env` and the tofu outputs itself; steps can be named (`refresh.py airflow`). The rest of
this section is what it runs, for doing one step by hand.

The workflows in `workflows/` are templates: secrets and names come from environment variables.
Load them from `.env` and the tofu outputs, in a PowerShell session in this folder:

```powershell
Get-Content .env | Where-Object { $_ -notmatch 'REVIEWER|REQUESTER' -and $_ -match '^([A-Z_][A-Z0-9_]*)=(.+)$' } | ForEach-Object { Set-Item "env:$($Matches[1])" $Matches[2] }
$env:OM_HOST_PORT = "http://127.0.0.1:8585/api"
$env:GCP_PROJECT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" project_id
$env:GOOGLE_CLOUD_PROJECT = $env:GCP_PROJECT
$env:LAKE_BUCKET = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" raw_bucket
$env:BQ_LOCATION = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" bronze_location
$env:OM_SERVICE_ACCOUNT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" openmetadata_sa_email
```

### How it reaches GCP

No key file. The BigQuery and GCS workflows use the connectors' `gcp_adc` credentials (the
host's `gcloud auth application-default login`) with `gcpImpersonateServiceAccount` set to
`OM_SERVICE_ACCOUNT`, so every call runs as that account: metadata viewer on the bronze,
silver and gold datasets, job user for the connector's `INFORMATION_SCHEMA` queries, and read-only on the
lake bucket (`infra/terraform/openmetadata-iam.tf`). On a GCP VM the same templates work with the
VM's own service account as the ADC source. Profiling and sample data are off: nothing reads rows.

### Order

1. **Source APIs**: `..\.venv\Scripts\python register_apis.py` registers each source API as an
   API service with an endpoint per thing the extracts pull (`f1data.openmetadata.api_endpoints`),
   the start of every lineage path. Rerun it when an extract pulls something new.
2. **BigQuery**: first list what people published and what is waiting, with
   `..\.venv\Scripts\python approved_wording.py` ("Changing descriptions" above), then
   `..\.venv-om\Scripts\metadata ingest -c workflows\bigquery.yaml`
3. **Lake**: the GCS connector needs a manifest saying which prefixes are tables (and which hold
   source files, the FIA PDFs: one container each, no schema). List the
   bucket, then write it to `generated/` (gitignored), where `workflows\gcs.yaml` reads it:

   ```powershell
   New-Item -ItemType Directory -Force generated | Out-Null
   gcloud storage ls "gs://$env:LAKE_BUCKET/**" "--impersonate-service-account=$env:OM_SERVICE_ACCOUNT" | Out-File -Encoding utf8 generated\objects.txt
   ..\.venv\Scripts\python write_lake_manifest.py generated\objects.txt
   ..\.venv-om\Scripts\metadata ingest -c workflows\gcs.yaml
   ```

   Rewrite the manifest when a lake table gets its first files. A Python caller (a later Airflow
   task) can build it with `f1data.openmetadata.lake_manifest` from any listing.
4. **dbt**: after a `dbt build` in `dbt/`, write `catalog.json` to a subfolder so that
   `run_results.json` keeps the build's test results (`docs generate` writes its own), point
   `DBT_TARGET` at `dbt/target` as an absolute path (the reader doesn't resolve relative ones),
   then ingest:

   ```powershell
   Push-Location ..\dbt; dbt docs generate "--target-path" target/docs; Pop-Location
   $env:DBT_TARGET = (Resolve-Path ..\dbt\target).Path -replace '\\', '/'
   ..\.venv-om\Scripts\metadata ingest -c workflows\dbt.yaml
   ..\.venv\Scripts\python refresh.py "--after-dbt"
   ..\.venv\Scripts\python classify_tests.py
   ```

   The ingestion only adds edges, so `--after-dbt` deletes the dbt edges in silver and gold
   that the manifest no longer has, a removed model's included. Edges that didn't come from dbt stay.
   It also leaves the description of a metric or a source table as it first was, so the same command brings changes over, and
   lists what the bot may not do: rename a metric whose label changed.

   Only the tests of the last dbt run get new results, so `dbt test` everything first for a full picture.
   `classify_tests.py` sets each test's data quality dimension, which the connector doesn't, from what dbt
   declares (`dbt/README.md`, "Tests"). OpenMetadata leaves out tests with no single column to sit on
   (`unique` over an expression) and shows a dbt warning as failed.
5. **Reports**: `..\.venv\Scripts\python register_reports.py` puts the gold tables and their metrics
   in a data product, so it goes after dbt. The metrics come with dbt (`dbt/README.md`, "Metrics"); one taken out there has to be
   deleted here by hand.
6. **Airflow**: the DAGs and their declared lineage, from the local stack's metadata database
   (`astro dev start` in `airflow/` first). The connector imports Airflow itself, which doesn't run on
   Windows, so it runs in the image in `ingestion/` (same Airflow version as the stack), reaching the
   database and this server on the host:

   ```powershell
   docker build -t f1data-om-ingestion ingestion
   docker run --rm --add-host=host.docker.internal:host-gateway -v "${PWD}/workflows:/om/workflows:ro" `
     -e OM_HOST_PORT=http://host.docker.internal:8585/api -e OM_BOT_JWT `
     -e AIRFLOW_HOST_PORT=http://localhost:8080 -e AIRFLOW_DB_HOST_PORT=host.docker.internal:5432 `
     -e AIRFLOW_DB_USER=postgres -e AIRFLOW_DB_PASSWORD=postgres -e AIRFLOW_DB_NAME=postgres `
     f1data-om-ingestion ingest -c workflows/airflow.yaml
   ```

   The database settings are Astro's local defaults. `refresh.py` first starts the workflow without
   running it (`ingestion/preflight.py`: config, OpenMetadata and its token, the database), then
   deletes every DAG's edges
   (`--clear-dag-lineage`), so an edge a declaration drops goes too; the workflow's own
   `overrideLineage` would do that before every edge it writes, leaving one per DAG (2.1.2.0), so
   it's off. By hand, clear first the same way. Edges only land on entities that exist, so steps 1
   to 3 come first.

The service names in the workflows are `f1data.openmetadata.LAKE_SERVICE`, `BIGQUERY_SERVICE` and
`PIPELINE_SERVICE`; the declarations name entities under them, so change them together.

OpenMetadata's OpenLineage endpoint (`/v1/openlineage/lineage`) isn't used: it looks for a pipeline
named `<namespace>-<job>`, never the DAG the connector ingests, and an edge it wrote would replace
the DAG on an edge the connector drew. Its `autoCreateEntities` setting is best off, so nothing posted
there can create tables.

## Moving to a VM

Nothing here is tied to this machine: named volumes, settings in `.env`, keys in `keys/`. On a VM,
copy the folder with its `.env` and `keys/`, set `OM_RESTART=unless-stopped`, keep `OM_BIND` on
localhost behind a proxy or IAP tunnel, and run the workflows there with the VM's service account
allowed to impersonate (or replace) the ingestion account.
