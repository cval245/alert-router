variable "region" {
  description = "Region whose CloudWatch alarms are routed. Apply this stack once per region you use."
  type        = string
}

variable "name" {
  description = "Prefix for every resource."
  type        = string
  default     = "alert-router"
}

variable "router_hostname" {
  description = "Hostname of the router (the Azure stack's router_hostname output)."
  type        = string
}

variable "ingest_token" {
  description = "The Azure stack's ingest_token output."
  type        = string
  sensitive   = true
}

variable "forward_all_alarms" {
  description = "Route every CloudWatch alarm in this region through EventBridge, with no per-alarm setup."
  type        = bool
  default     = true
}

variable "default_alarm_severity" {
  description = "Severity for forwarded alarms that do not say otherwise. Put 'severity=warning' (or info) in an alarm's description to override it."
  type        = string
  default     = "critical"

  validation {
    condition     = contains(["critical", "warning"], var.default_alarm_severity)
    error_message = "Must be critical or warning."
  }
}

variable "deadman_emails" {
  description = "Emailed directly by AWS when the router itself stops responding. Empty skips the dead-man's switch (only create it from one region)."
  type        = list(string)
  default     = []
}
