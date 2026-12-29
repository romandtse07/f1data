# The organisation enforces domain-restricted sharing (iam.allowedPolicyMemberDomains), allowing
# only principals in the organisation. It has no directory, so the human login (var.project_email,
# a personal account) is outside it, and new grants naming it are refused. For this project only,
# the legacy constraint is replaced by the managed one, which allows that one login as well as
# everything in the organisation (its projects' service accounts included).

data "google_project" "this" {
  project_id = var.project_id

  lifecycle {
    # org_id is empty for a project under a folder; the policy below would then allow no org.
    postcondition {
      condition     = self.org_id != ""
      error_message = "The project has no direct organisation parent: set the organisation in allowed_policy_members by hand."
    }
  }
}

resource "google_org_policy_policy" "legacy_member_domains" {
  provider = google.quota
  name     = "projects/${var.project_id}/policies/iam.allowedPolicyMemberDomains"
  parent   = "projects/${var.project_id}"

  spec {
    rules {
      allow_all = "TRUE"
    }
  }

  depends_on = [google_org_policy_policy.allowed_policy_members]
}

resource "google_org_policy_policy" "allowed_policy_members" {
  provider = google.quota
  name     = "projects/${var.project_id}/policies/iam.managed.allowedPolicyMembers"
  parent   = "projects/${var.project_id}"

  spec {
    rules {
      enforce = "TRUE"
      parameters = jsonencode({
        allowedMemberSubjects = ["user:${var.project_email}"]
        allowedPrincipalSets  = ["//cloudresourcemanager.googleapis.com/organizations/${data.google_project.this.org_id}"]
      })
    }
  }

  depends_on = [google_project_service.apis]
}
