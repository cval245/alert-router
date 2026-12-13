locals {
  base_url = "https://${azurerm_function_app_flex_consumption.this.default_hostname}"
}

output "function_app_name" {
  description = "Deploy the code with: func azure functionapp publish <this>"
  value       = azurerm_function_app_flex_consumption.this.name
}

output "resource_group_name" {
  value = azurerm_resource_group.this.name
}

output "router_hostname" {
  description = "Pass to the AWS stack as router_hostname."
  value       = azurerm_function_app_flex_consumption.this.default_hostname
}

output "ingest_token" {
  description = "Pass to the AWS stack as ingest_token."
  value       = random_password.ingest_token.result
  sensitive   = true
}

output "health_url" {
  value = "${local.base_url}/api/health"
}

output "status_page_url" {
  description = "Open alerts and recent history. Treat as a password."
  value       = "${local.base_url}/api/alerts?t=${random_password.view_token.result}"
  sensitive   = true
}

output "generic_ingest_url" {
  description = "POST JSON here from anything that is not CloudWatch or Azure Monitor."
  value       = "${local.base_url}/api/ingest/generic?token=${random_password.ingest_token.result}"
  sensitive   = true
}

output "action_group_id" {
  description = "Attach to Azure Monitor alert rules if route_all_subscription_alerts is false."
  value       = azurerm_monitor_action_group.router.id
}

output "ntfy_subscribe_url" {
  description = "Subscribe to this topic in the ntfy mobile app. Treat as a password."
  value       = var.enable_push ? "${var.ntfy_server}/${local.ntfy_topic}" : ""
  sensitive   = true
}

output "email_sender" {
  description = "Allow-list this address so alert mail is not filtered as spam."
  value       = local.email_enabled ? "DoNotReply@${azurerm_email_communication_service_domain.this[0].from_sender_domain}" : ""
}
