output "critical_topic_arn" {
  description = "Alarm/OK action for alarms that should page."
  value       = aws_sns_topic.alerts["critical"].arn
}

output "warning_topic_arn" {
  description = "Alarm/OK action for alarms that should only notify."
  value       = aws_sns_topic.alerts["warning"].arn
}

output "deadman_alarm" {
  value = local.deadman ? aws_cloudwatch_metric_alarm.deadman[0].alarm_name : ""
}
