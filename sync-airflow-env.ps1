function Get-TofuOutput($name) {
  $value = tofu "-chdir=infra/terraform" output "-var-file=prod.tfvars" -raw $name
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
# airflow_sa is read only by branches cut before the hooks stopped naming an identity; drop it once none is in flight.
AIRFLOW_VAR_AIRFLOW_SA=$sa
AIRFLOW_VAR_GCP_PROJECT=$project
AIRFLOW_VAR_BRONZE_LOCATION=$bqLocation
AIRFLOW_CONN_GOOGLE_CLOUD_DEFAULT={"conn_type":"google_cloud_platform","extra":{"project":"$project","impersonation_chain":"$sa"}}
"@ | Set-Content -Encoding ascii airflow/.env
