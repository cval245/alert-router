terraform {
  required_version = ">= 1.6"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = ">= 4.30, < 5.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

provider "azurerm" {
  features {}
  subscription_id = var.subscription_id
}

resource "random_string" "suffix" {
  length  = 6
  special = false
  upper   = false
}

# Shared secret that alert sources put in the webhook URL.
resource "random_password" "ingest_token" {
  length  = 40
  special = false
}

# Signs the acknowledge links.
resource "random_password" "signing_secret" {
  length  = 48
  special = false
}

# Opens the status page.
resource "random_password" "view_token" {
  length  = 32
  special = false
}

resource "random_string" "ntfy_topic" {
  length  = 28
  special = false
  upper   = false
}

locals {
  unique        = "${var.name}-${random_string.suffix.result}"
  email_enabled = length(var.email_recipients) > 0
  ntfy_topic    = var.enable_push ? "alerts-${random_string.ntfy_topic.result}" : ""
}

resource "azurerm_resource_group" "this" {
  name     = "rg-${var.name}"
  location = var.location
}

# ------------------------------------------------------------------- storage

resource "azurerm_storage_account" "this" {
  name                            = substr(replace("${var.name}${random_string.suffix.result}", "-", ""), 0, 24)
  resource_group_name             = azurerm_resource_group.this.name
  location                        = azurerm_resource_group.this.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
}

resource "azurerm_storage_container" "deployments" {
  name                  = "deployments"
  storage_account_id    = azurerm_storage_account.this.id
  container_access_type = "private"
}

# ------------------------------------------------------------------- logging

resource "azurerm_log_analytics_workspace" "this" {
  name                = "log-${local.unique}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
}

resource "azurerm_application_insights" "this" {
  name                = "appi-${local.unique}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  workspace_id        = azurerm_log_analytics_workspace.this.id
  application_type    = "web"
}

# --------------------------------------------------------------------- email

resource "azurerm_email_communication_service" "this" {
  count               = local.email_enabled ? 1 : 0
  name                = "email-${local.unique}"
  resource_group_name = azurerm_resource_group.this.name
  data_location       = var.email_data_location
}

resource "azurerm_email_communication_service_domain" "this" {
  count             = local.email_enabled ? 1 : 0
  name              = "AzureManagedDomain"
  email_service_id  = azurerm_email_communication_service.this[0].id
  domain_management = "AzureManaged"
}

resource "azurerm_communication_service" "this" {
  count               = local.email_enabled ? 1 : 0
  name                = "acs-${local.unique}"
  resource_group_name = azurerm_resource_group.this.name
  data_location       = var.email_data_location
}

resource "azurerm_communication_service_email_domain_association" "this" {
  count                    = local.email_enabled ? 1 : 0
  communication_service_id = azurerm_communication_service.this[0].id
  email_service_domain_id  = azurerm_email_communication_service_domain.this[0].id
}

# -------------------------------------------------------------- function app

resource "azurerm_service_plan" "this" {
  name                = "plan-${local.unique}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  os_type             = "Linux"
  sku_name            = "FC1"
}

resource "azurerm_function_app_flex_consumption" "this" {
  name                = "func-${local.unique}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  service_plan_id     = azurerm_service_plan.this.id

  storage_container_type      = "blobContainer"
  storage_container_endpoint  = "${azurerm_storage_account.this.primary_blob_endpoint}${azurerm_storage_container.deployments.name}"
  storage_authentication_type = "StorageAccountConnectionString"
  storage_access_key          = azurerm_storage_account.this.primary_access_key

  runtime_name           = "python"
  runtime_version        = "3.12"
  instance_memory_in_mb  = 512
  maximum_instance_count = 40

  site_config {
    application_insights_connection_string = azurerm_application_insights.this.connection_string
  }

  app_settings = {
    ALERTS_STORAGE = azurerm_storage_account.this.primary_connection_string
    INGEST_TOKEN   = random_password.ingest_token.result
    SIGNING_SECRET = random_password.signing_secret.result
    VIEW_TOKEN     = random_password.view_token.result

    TEAMS_WEBHOOK_URL = var.teams_webhook_url
    NTFY_SERVER       = var.ntfy_server
    NTFY_TOPIC        = local.ntfy_topic
    NTFY_TOKEN        = var.ntfy_token

    EMAIL_CONNECTION_STRING = local.email_enabled ? azurerm_communication_service.this[0].primary_connection_string : ""
    EMAIL_FROM              = local.email_enabled ? "DoNotReply@${azurerm_email_communication_service_domain.this[0].from_sender_domain}" : ""
    EMAIL_TO                = join(",", var.email_recipients)

    CHANNELS_CRITICAL = join(",", lookup(var.channels, "critical", []))
    CHANNELS_WARNING  = join(",", lookup(var.channels, "warning", []))
    CHANNELS_INFO     = join(",", lookup(var.channels, "info", []))
    REPEAT_SEVERITIES = join(",", var.repeat_severities)
    REMINDER_CHANNELS = join(",", var.reminder_channels)
    REPEAT_MINUTES    = tostring(var.repeat_minutes)
    MAX_REPEATS       = tostring(var.max_repeats)
  }

  depends_on = [azurerm_communication_service_email_domain_association.this]
}

# ------------------------------------------------- Azure Monitor -> the router

resource "azurerm_monitor_action_group" "router" {
  name                = "ag-${var.name}"
  resource_group_name = azurerm_resource_group.this.name
  short_name          = "alertrouter"

  webhook_receiver {
    name                    = "alert-router"
    service_uri             = "https://${azurerm_function_app_flex_consumption.this.default_hostname}/api/ingest/azure?token=${random_password.ingest_token.result}"
    use_common_alert_schema = true
  }
}

# Adds the action group to every alert fired in the subscription, so existing
# and future alert rules reach the router without being edited one by one.
resource "azurerm_monitor_alert_processing_rule_action_group" "all" {
  count                = var.route_all_subscription_alerts ? 1 : 0
  name                 = "apr-${var.name}-route-all"
  resource_group_name  = azurerm_resource_group.this.name
  scopes               = ["/subscriptions/${var.subscription_id}"]
  add_action_group_ids = [azurerm_monitor_action_group.router.id]
  description          = "Send every fired alert to the alert router."
}
