# Writes airflow/.env, next to this script, from the tofu outputs. Rerun it after an infra change.
$terraform = Join-Path $PSScriptRoot "../infra/terraform"

function Get-TofuOutput($name) {
  $value = tofu "-chdir=$terraform" output "-var-file=prod.tfvars" -raw $name
  if ($LASTEXITCODE -ne 0 -or -not $value) {
    throw "tofu output '$name' failed or is empty; run tofu apply first. airflow/.env not written."
  }
  return $value
}

$bucket = Get-TofuOutput raw_bucket
$sa = Get-TofuOutput airflow_sa_email
$project = Get-TofuOutput project_id
$bqLocation = Get-TofuOutput bronze_location
@"
AIRFLOW_VAR_RAW_BUCKET=$bucket
AIRFLOW_VAR_GCP_PROJECT=$project
AIRFLOW_VAR_BRONZE_LOCATION=$bqLocation
AIRFLOW_CONN_GOOGLE_CLOUD_DEFAULT={"conn_type":"google_cloud_platform","extra":{"project":"$project","impersonation_chain":"$sa"}}
"@ | Set-Content -Encoding ascii (Join-Path $PSScriptRoot ".env")
