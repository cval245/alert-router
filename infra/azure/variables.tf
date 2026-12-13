variable "subscription_id" {
  description = "Azure subscription that hosts the router."
  type        = string
}

variable "name" {
  description = "Short lowercase name used as a prefix for every resource."
  type        = string
  default     = "alert-router"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.name))
    error_message = "Use 3-21 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "location" {
  description = "Azure region. Must support the Flex Consumption plan."
  type        = string
  default     = "eastus2"
}

variable "teams_webhook_url" {
  description = "URL of the Teams workflow created from the 'Send webhook alerts to a channel' template. Empty disables Teams."
  type        = string
  default     = ""
  sensitive   = true
}

variable "email_recipients" {
  description = "Addresses that receive alert emails. Empty disables email and skips the Communication Services resources."
  type        = list(string)
  default     = []
}

variable "email_data_location" {
  description = "Data residency for Azure Communication Services (for example 'United States', 'Europe', 'UK')."
  type        = string
  default     = "United States"
}

variable "enable_push" {
  description = "Send mobile push through ntfy. A long random topic name is generated; anyone who knows it can read the alerts."
  type        = bool
  default     = true
}

variable "ntfy_server" {
  description = "ntfy server root. Point this at your own server to keep alert text off the public ntfy.sh service."
  type        = string
  default     = "https://ntfy.sh"
}

variable "ntfy_token" {
  description = "Access token, if your ntfy server requires one."
  type        = string
  default     = ""
  sensitive   = true
}

variable "channels" {
  description = "Channels (teams, email, push) used for each severity."
  type        = map(list(string))
  default = {
    critical = ["teams", "email", "push"]
    warning  = ["teams", "email"]
    info     = ["teams"]
  }
}

variable "repeat_severities" {
  description = "Severities that are re-sent until someone acknowledges."
  type        = list(string)
  default     = ["critical"]
}

variable "reminder_channels" {
  description = "Channels used for reminders. Email is left out by default because the Azure-managed sender domain allows only 10 emails an hour."
  type        = list(string)
  default     = ["teams", "push"]
}

variable "repeat_minutes" {
  description = "Minutes between reminders for an unacknowledged alert."
  type        = number
  default     = 10
}

variable "max_repeats" {
  description = "Reminders sent before giving up on an unacknowledged alert."
  type        = number
  default     = 6
}

variable "route_all_subscription_alerts" {
  description = "Attach the router to every Azure Monitor alert fired in this subscription. Set false to attach the action group to alert rules yourself."
  type        = bool
  default     = true
}
