terraform {
  required_version = ">= 1.5"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.81" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
  }
}
provider "azurerm" {
  features {}
}

variable "image" { type = string }          # ghcr.io/<owner>/<repo>:<tag>, lowercase
variable "github_subject" { type = string } # see README
variable "alert_email" { type = string }
variable "chaos_key" {
  type      = string
  sensitive = true
}
variable "location" {
  type    = string
  default = "centralindia"
}

data "azurerm_client_config" "me" {}
resource "random_string" "s" {
  length  = 6
  upper   = false
  special = false
}
resource "azurerm_resource_group" "rg" {
  name     = "rg-clinic"
  location = var.location
}
resource "azurerm_storage_account" "sa" {
  name                            = "clinic${random_string.s.result}"
  resource_group_name             = azurerm_resource_group.rg.name
  location                        = var.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
}
resource "azurerm_storage_table" "t" {
  name               = "bookings"
  storage_account_id = azurerm_storage_account.sa.id
}
resource "azurerm_user_assigned_identity" "app" {
  name                = "id-clinic-app"
  resource_group_name = azurerm_resource_group.rg.name
  location            = var.location
}
resource "azurerm_role_assignment" "table" {
  scope                = azurerm_storage_table.t.resource_manager_id
  role_definition_name = "Storage Table Data Contributor"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}
resource "azurerm_log_analytics_workspace" "log" {
  name                = "log-clinic"
  resource_group_name = azurerm_resource_group.rg.name
  location            = var.location
  retention_in_days   = 30
}
resource "azurerm_container_app_environment" "env" {
  name                       = "cae-clinic"
  resource_group_name        = azurerm_resource_group.rg.name
  location                   = var.location
  log_analytics_workspace_id = azurerm_log_analytics_workspace.log.id
}
resource "azurerm_container_app" "app" {
  name                         = "ca-clinic"
  resource_group_name          = azurerm_resource_group.rg.name
  container_app_environment_id = azurerm_container_app_environment.env.id
  revision_mode                = "Multiple"
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }
  secret {
    name  = "chaos-key"
    value = var.chaos_key
  }
  template {
    min_replicas = 1
    max_replicas = 1
    container {
      name   = "web"
      image  = var.image
      cpu    = 0.25
      memory = "0.5Gi"
      env {
        name  = "TABLE_ENDPOINT"
        value = azurerm_storage_account.sa.primary_table_endpoint
      }
      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.app.client_id
      }
      env {
        name        = "CHAOS_KEY"
        secret_name = "chaos-key"
      }
      startup_probe {
        transport               = "HTTP"
        port                    = 8000
        path                    = "/health"
        interval_seconds        = 5
        failure_count_threshold = 10
      }
      liveness_probe {
        transport               = "HTTP"
        port                    = 8000
        path                    = "/health"
        interval_seconds        = 10
        failure_count_threshold = 3
      }
      readiness_probe {
        transport               = "HTTP"
        port                    = 8000
        path                    = "/ready"
        timeout                 = 10
        interval_seconds        = 10
        failure_count_threshold = 3
      }
    }
  }
  ingress {
    external_enabled = true
    target_port      = 8000
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }
  lifecycle { # after creation, only the pipeline changes revisions and traffic
    ignore_changes = [template, ingress[0].traffic_weight]
  }
  depends_on = [azurerm_role_assignment.table, azurerm_storage_table.t]
}

# Passwordless deploys from GitHub
resource "azurerm_user_assigned_identity" "gh" {
  name                = "id-clinic-github"
  resource_group_name = azurerm_resource_group.rg.name
  location            = var.location
}
resource "azurerm_federated_identity_credential" "gh" {
  name                      = "github-main"
  user_assigned_identity_id = azurerm_user_assigned_identity.gh.id
  issuer                    = "https://token.actions.githubusercontent.com"
  audience                  = ["api://AzureADTokenExchange"]
  subject                   = var.github_subject
}
# Resource group scope: updating the app also needs "join" on its environment
resource "azurerm_role_assignment" "gh_apps" {
  scope                = azurerm_resource_group.rg.id
  role_definition_name = "Container Apps Contributor"
  principal_id         = azurerm_user_assigned_identity.gh.principal_id
}
resource "azurerm_role_assignment" "gh_identity" {
  scope                = azurerm_user_assigned_identity.app.id
  role_definition_name = "Managed Identity Operator"
  principal_id         = azurerm_user_assigned_identity.gh.principal_id
}

resource "azurerm_monitor_action_group" "mail" {
  name                = "ag-clinic"
  resource_group_name = azurerm_resource_group.rg.name
  short_name          = "clinic"
  email_receiver {
    name          = "me"
    email_address = var.alert_email
  }
}
resource "azurerm_monitor_metric_alert" "restart" {
  name                = "clinic-restarted"
  resource_group_name = azurerm_resource_group.rg.name
  scopes              = [azurerm_container_app.app.id]
  severity            = 2
  frequency           = "PT1M"
  window_size         = "PT5M"
  criteria {
    metric_namespace = "Microsoft.App/containerApps"
    metric_name      = "RestartCount"
    aggregation      = "Maximum"
    operator         = "GreaterThan"
    threshold        = 0
  }
  action {
    action_group_id = azurerm_monitor_action_group.mail.id
  }
}

output "url" { value = "https://${azurerm_container_app.app.ingress[0].fqdn}" }
output "AZURE_CLIENT_ID" { value = azurerm_user_assigned_identity.gh.client_id }
output "AZURE_TENANT_ID" { value = data.azurerm_client_config.me.tenant_id }
output "AZURE_SUBSCRIPTION_ID" { value = data.azurerm_client_config.me.subscription_id }
