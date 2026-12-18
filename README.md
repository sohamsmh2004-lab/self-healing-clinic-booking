# Self-Healing Clinic Appointment Booking System
> Demonstration project. Do not store real patient information.

## Overview and problem
Clinics lose bookings when a booking site crashes or a bad update ships. This app restarts after a crash and keeps a failing release away from users.

**Objectives:** reliable booking, no double bookings, infrastructure as code, tested releases, observable failures.

**Features:** atomic slot booking, validation (90-day window, no past times), persistent storage, health probes, automatic restart, release rollback, email alert, passwordless Azure access.

**Stack:** Python, Flask, Gunicorn, HTML/CSS, Pytest, Docker, GitHub Actions, GHCR, Terraform, Azure Container Apps, Table Storage, Managed Identity, Azure Monitor.

[![Architecture diagram](https://gitdiagram.com/diagram-badge.svg)](https://gitdiagram.com/sohamsmh2004-lab/self-healing-clinic-booking?utm_source=readme&utm_medium=badge)
## Architecture
```mermaid
flowchart LR
  U[Patient] --> A[Container App]
  A -->|Managed Identity| T[(Table Storage)]
  G[GitHub Actions] -->|image| R[GHCR]
  G -->|OIDC deploy| A
  R --> A
  A --> M[Azure Monitor] --> E[Email]
```

## Structure
```
app.py  test_app.py  requirements.txt  Dockerfile  .dockerignore  .gitignore  README.md
templates/index.html
infra/main.tf  infra/terraform.tfvars.example
.github/workflows/deploy.yml
```

## Run locally
    python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
    pip install -r requirements.txt pytest
    python -m pytest
    flask --app app run
Local bookings are in memory and disappear on restart.

## Docker
    docker build -t clinic .
    docker run --rm -p 8000:8000 clinic
Open http://localhost:8000

## Azure prerequisites
Azure subscription with Owner access (needed for role assignments), Azure CLI, Terraform 1.5+, GitHub CLI.

## Deploy (bash; use Git Bash or WSL on Windows)
1. Push to `main`. Tests and build run; deploy is skipped. Make the GHCR package **public**.
2. Prepare Azure:

       az login
       export ARM_SUBSCRIPTION_ID=$(az account show --query id -o tsv)
       for p in Microsoft.App Microsoft.OperationalInsights Microsoft.Storage Microsoft.Insights Microsoft.ManagedIdentity; do az provider register -n $p --wait; done

3. Get the OIDC subject (repos created, renamed or moved after 15 July 2026):

       gh api repos/OWNER/REPO --jq '"repo:\(.owner.login)@\(.owner.id)/\(.name)@\(.id):ref:refs/heads/main"'

   Older repos normally use `repo:OWNER/REPO:ref:refs/heads/main`.
4. Create resources (**this can incur charges**):

       cd infra
       cp terraform.tfvars.example terraform.tfvars   # edit it
       terraform init && terraform fmt -check && terraform validate
       terraform plan -out=main.tfplan
       terraform apply main.tfplan

   Commit `.terraform.lock.hcl`. State contains secrets and stays only on your machine.
5. In GitHub (Settings > Secrets and variables > Actions > **Variables**) add `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` from the Terraform outputs. No GitHub Secrets are needed.
6. Run the workflow (Actions > test-build-deploy > Run workflow).

## CI/CD
Test and validate, then build an image tagged with the commit SHA, then create a revision with no traffic. Its `/ready` must report the new revision name before traffic moves. The public URL is checked next; only then is the old revision deactivated. If anything fails, traffic is restored and verified, and the log says so if it could not be.

Probes: startup and liveness use `/health`; readiness uses `/ready`, so a storage outage also takes the app out of service.

Pipeline identity: Container Apps Contributor on the resource group and Managed Identity Operator on the app identity.

## Two kinds of recovery
| | Container restart | Release rollback |
|---|---|---|
| Trigger | Process exits or liveness fails | New revision fails a check |
| Done by | Container Apps | The pipeline |

## Demonstrations
Set `URL` to the Terraform `url` output and `KEY` to your chaos key. Make a booking first.

**Crash** (watch in a second terminal):

    while true; do date +%T; curl -s -o /dev/null -w "%{http_code}\n" --max-time 3 $URL/health; sleep 1; done
    curl -X POST -H "X-Chaos-Key: $KEY" $URL/crash

After recovery, book the same slot again. "That time is taken" proves the data survived.

**Rollback:** run the workflow with `simulate_failure` ticked. The run should fail and the site should stay up.

    az containerapp revision list -n ca-clinic -g rg-clinic --all -o table

## Monitoring
An alert checks `RestartCount` every minute over 5 minutes and emails `alert_email`. The count is cumulative per replica, so the alert can stay active after recovery. Logs:

    az containerapp logs show -n ca-clinic -g rg-clinic --follow

## Troubleshooting
- **Image pull fails:** package not public, or wrong lowercase name or tag.
- **OIDC login fails:** `github_subject` does not match the subject in the error.
- **AuthorizationFailed:** wait a few minutes for role assignments, then check which action is named.
- **/ready returns 503:** check the storage role and logs.
- **No email:** check spam and the fired alerts in Azure Monitor.

## Cost
One replica runs continuously; Storage and Log Analytics bill by use. Check current pricing and set a budget alert.

## Cleanup
    cd infra && terraform destroy
Delete the GHCR package separately.

## Pre-deployment checklist
- [ ] Tests pass and Docker image runs locally
- [ ] `terraform validate` passes and the plan is reviewed
- [ ] Budget alert set; no tfvars or state in Git

## Post-deployment checklist
- [ ] `/health` and `/ready` return 200
- [ ] Booking works; duplicate is refused
- [ ] Booking survives the crash drill; alert email arrives
- [ ] Simulated release failure leaves the old version live

## Limitations
Single replica (brief outage on crash), no login, CSRF protection, cancellation or rate limiting. Storage account keys remain enabled for Terraform. Local Terraform state. After the first apply, Terraform ignores the app template (image, probes, variables). To apply template edits, set `image` to the current commit SHA and run `terraform apply -replace=azurerm_container_app.app` (causes downtime; the URL may stay the same but check it).

## Conclusion
The project shows tested delivery, restart and rollback in a small system that can be explained end to end.
