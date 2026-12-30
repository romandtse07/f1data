# OpenMetadata

A self-hosted OpenMetadata catalog of the lake bucket, the `bronze` and `silver` datasets
(`bronze.<source>__<endpoint>`, `silver.<domain>__<model>`) and the dbt project, with table-level lineage from Airflow. It runs on demand from this folder: server,
PostgreSQL, OpenSearch and Fuseki (the RDF store, beta, on). Ingestion runs from the host in its
own venv, `.venv-om`; nothing in the stack schedules it.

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
without `--first-login` (it asks for the admin password), it:

- gives `ingestion-bot` the role `bootstrap.SPARQL_ROLE`, which allows read-only SPARQL only, for
  the MCP `sparql_query` tool;
- writes the bot's token (a JWT signed by the key in `keys/`) into `.env` as `OM_BOT_JWT`,
  generating one without expiry if the bot has none or its own expires within a day. It's the
  only credential the workflows
  hold. Self sign-up is off.

Rerunning it changes nothing that is already in place.

## .venv-om

The ingestion CLI has its own venv, like `.venv-dbt`. From the repo root:

```powershell
.venv\Scripts\python -m venv .venv-om
.venv-om\Scripts\python -m pip install -r openmetadata\requirements-om.txt
```

The two scripts here (`write_lake_manifest.py`, `push_lineage.py`) use only `f1data` and the
standard library, and run with the main `.venv`.

## Ingestion

The workflows in `workflows/` are templates: secrets and names come from environment variables.
Load them from `.env` and the tofu outputs, in a PowerShell session in this folder:

```powershell
Get-Content .env | Where-Object { $_ -match '^([A-Z_][A-Z0-9_]*)=(.+)$' } | ForEach-Object { Set-Item "env:$($Matches[1])" $Matches[2] }
$env:OM_HOST_PORT = "http://localhost:8585/api"
$env:GCP_PROJECT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" project_id
$env:GOOGLE_CLOUD_PROJECT = $env:GCP_PROJECT
$env:LAKE_BUCKET = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" raw_bucket
$env:BQ_LOCATION = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" bronze_location
$env:OM_SERVICE_ACCOUNT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" openmetadata_sa_email
```

### How it reaches GCP

No key file. The BigQuery and GCS workflows use the connectors' `gcp_adc` credentials (the
host's `gcloud auth application-default login`) with `gcpImpersonateServiceAccount` set to
`OM_SERVICE_ACCOUNT`, so every call runs as that account: metadata viewer on the bronze and
silver datasets, job user for the connector's `INFORMATION_SCHEMA` queries, and read-only on the
lake bucket (`infra/terraform/openmetadata-iam.tf`). On a GCP VM the same templates work with the
VM's own service account as the ADC source. Profiling and sample data are off: nothing reads rows.

### Order

1. **BigQuery**: `..\.venv-om\Scripts\metadata ingest -c workflows\bigquery.yaml`
2. **Lake**: the GCS connector needs a manifest saying which prefixes are tables. List the
   bucket, then write it to `generated/` (gitignored), where `workflows\gcs.yaml` reads it:

   ```powershell
   New-Item -ItemType Directory -Force generated | Out-Null
   gcloud storage ls "gs://$env:LAKE_BUCKET/**" "--impersonate-service-account=$env:OM_SERVICE_ACCOUNT" | Out-File -Encoding utf8 generated\objects.txt
   ..\.venv\Scripts\python write_lake_manifest.py generated\objects.txt
   ..\.venv-om\Scripts\metadata ingest -c workflows\gcs.yaml
   ```

   Rewrite the manifest when a lake table gets its first files. A Python caller (a later Airflow
   task) can build it with `f1data.openmetadata.lake_manifest` from any listing.
3. **dbt**: after a `dbt build` in `dbt/`, write `catalog.json` to a subfolder so that
   `run_results.json` keeps the build's test results (`docs generate` writes its own), point
   `DBT_TARGET` at `dbt/target` as an absolute path (the reader doesn't resolve relative ones),
   then ingest:

   ```powershell
   Push-Location ..\dbt; dbt docs generate "--target-path" target/docs; Pop-Location
   $env:DBT_TARGET = (Resolve-Path ..\dbt\target).Path -replace '\\', '/'
   ..\.venv-om\Scripts\metadata ingest -c workflows\dbt.yaml
   ```
4. **Airflow lineage**: the local stack's OpenLineage transport writes events to a file in the
   scheduler container (`log_file_path` in `airflow/Dockerfile`'s transport setting; see
   `airflow/README.md`). Copy it out with `docker cp` into `generated/`, then:

   ```powershell
   ..\.venv\Scripts\python push_lineage.py generated\openlineage_events.jsonl "--dry-run"
   ..\.venv\Scripts\python push_lineage.py generated\openlineage_events.jsonl
   ```

   It sends one edge per input and output of each completed task, between the entities steps 1
   and 2 created (a lake table's container and its `bronze.<source>__<endpoint>` table, say) (names from `f1data.openmetadata`), and lists what it skipped: datasets nothing
   ingests (the FIA PDFs) and entities not ingested yet. Re-sending an edge is harmless.

The service names in the workflows are `f1data.openmetadata.LAKE_SERVICE` and
`BIGQUERY_SERVICE`; the lineage script resolves names under them, so change both together.

## Ontology

`load_ontology.py` loads a Turtle file as a native OpenMetadata ontology, binds its concepts to
tables and columns from a CSV (`f1data.openmetadata.BINDING_COLUMNS`; a column always comes with
the property of its concept that it holds), then captures a release and activates it. The file
stays the master copy: to change the ontology, delete it here and load again. `--dry-run`
previews the import and checks every binding against what is ingested, writing nothing.

```powershell
$env:GCP_PROJECT = tofu "-chdir=../infra/terraform" output "-var-file=prod.tfvars" "-raw" project_id
..\.venv\Scripts\python load_ontology.py NAME TTL "--bindings" CSV "--dry-run"
..\.venv\Scripts\python load_ontology.py NAME TTL "--bindings" CSV
..\.venv\Scripts\python load_ontology.py NAME "--delete"
```

What it keeps: classes become concepts, datatype and object properties become properties with
their domain, range and characteristics; annotations it doesn't support (`skos:altLabel` on a
property) are listed by `--dry-run`. Drafted SQL joins two concepts' tables only along a foreign
key or a binding of an object property, so bind those with care: never across id systems.
Agents reach it through the plain API (concept context, SPARQL on the active release); the MCP
`get_concept_context` tool reads glossary terms and metrics only, and its semantic tools need
embeddings configured.

## Moving to a VM

Nothing here is tied to this machine: named volumes, settings in `.env`, keys in `keys/`. On a VM,
copy the folder with its `.env` and `keys/`, set `OM_RESTART=unless-stopped`, keep `OM_BIND` on
localhost behind a proxy or IAP tunnel, and run the workflows there with the VM's service account
allowed to impersonate (or replace) the ingestion account.
