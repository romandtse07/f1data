variable "project_id" {
  type        = string
  description = "Project id"
}

variable "project_email" {
  type        = string
  description = "Your gcloud user, granted impersonation of the Airflow SA"
}