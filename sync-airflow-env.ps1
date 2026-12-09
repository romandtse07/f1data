$bucket = tofu "-chdir=infra/terraform" output "-var-file=prod.tfvars" -raw raw_bucket
$sa     = tofu "-chdir=infra/terraform" output "-var-file=prod.tfvars" -raw airflow_sa_email
$project = tofu "-chdir=infra/terraform" output "-var-file=prod.tfvars" -raw project_id
@"
AIRFLOW_VAR_RAW_BUCKET=$bucket
AIRFLOW_VAR_AIRFLOW_SA=$sa
AIRFLOW_CONN_GOOGLE_CLOUD_DEFAULT={"conn_type":"google_cloud_platform","extra":{"project":"$project"}}
"@ | Set-Content -Encoding ascii airflow/.env