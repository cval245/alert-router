terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0"
    }
  }
}

provider "aws" {
  region = var.region
}

# Route 53 health-check metrics only exist in us-east-1.
provider "aws" {
  alias  = "use1"
  region = "us-east-1"
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  severities = toset(["critical", "warning"])
  deadman    = length(var.deadman_emails) > 0
}

# ------------------------------------------------- CloudWatch -> SNS -> router

# One topic per severity. Use them as alarm actions (and OK actions), or let
# the EventBridge rule below forward every alarm automatically.
resource "aws_sns_topic" "alerts" {
  for_each = local.severities
  name     = "${var.name}-${each.key}"
}

data "aws_iam_policy_document" "alerts" {
  for_each = local.severities

  statement {
    sid       = "CloudWatchAlarms"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts[each.key].arn]

    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${data.aws_partition.current.partition}:cloudwatch:*:${data.aws_caller_identity.current.account_id}:alarm:*"]
    }
  }

  statement {
    sid       = "EventBridge"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts[each.key].arn]

    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
  }
}

resource "aws_sns_topic_policy" "alerts" {
  for_each = local.severities
  arn      = aws_sns_topic.alerts[each.key].arn
  policy   = data.aws_iam_policy_document.alerts[each.key].json
}

# The router must already be deployed: it answers the confirmation request.
resource "aws_sns_topic_subscription" "router" {
  for_each = local.severities

  topic_arn                       = aws_sns_topic.alerts[each.key].arn
  protocol                        = "https"
  endpoint                        = "https://${var.router_hostname}/api/ingest/aws?token=${var.ingest_token}&severity=${each.key}"
  endpoint_auto_confirms          = true
  confirmation_timeout_in_minutes = 2
}

# Every alarm entering or leaving ALARM in this region, except the alarms that
# auto scaling manages for itself.
resource "aws_cloudwatch_event_rule" "alarms" {
  count       = var.forward_all_alarms ? 1 : 0
  name        = "${var.name}-alarm-state-change"
  description = "Forward CloudWatch alarm state changes to the alert router."

  event_pattern = jsonencode({
    source        = ["aws.cloudwatch"]
    "detail-type" = ["CloudWatch Alarm State Change"]
    detail = {
      state     = { value = ["ALARM", "OK"] }
      alarmName = [{ "anything-but" = { prefix = "TargetTracking-" } }]
    }
  })
}

resource "aws_cloudwatch_event_target" "alarms" {
  count = var.forward_all_alarms ? 1 : 0
  rule  = aws_cloudwatch_event_rule.alarms[0].name
  arn   = aws_sns_topic.alerts[var.default_alarm_severity].arn

  depends_on = [aws_sns_topic_policy.alerts]
}

# --------------------------------------------------------- dead-man's switch
# AWS watches the router and emails people directly if it goes quiet, so an
# outage of the alerting path is itself an alert. This path does not use the
# router at all.

resource "aws_route53_health_check" "router" {
  count             = local.deadman ? 1 : 0
  type              = "HTTPS" # /api/health answers 503 when the router is unhealthy
  fqdn              = var.router_hostname
  port              = 443
  resource_path     = "/api/health"
  request_interval  = 30
  failure_threshold = 3
  regions           = ["us-east-1", "us-west-2", "eu-west-1"]

  tags = {
    Name = "${var.name}-health"
  }
}

resource "aws_sns_topic" "deadman" {
  count    = local.deadman ? 1 : 0
  provider = aws.use1
  name     = "${var.name}-deadman"
}

resource "aws_sns_topic_subscription" "deadman" {
  for_each = toset(var.deadman_emails)
  provider = aws.use1

  topic_arn = aws_sns_topic.deadman[0].arn
  protocol  = "email"
  endpoint  = each.value
}

resource "aws_cloudwatch_metric_alarm" "deadman" {
  count    = local.deadman ? 1 : 0
  provider = aws.use1

  alarm_name          = "${var.name}-is-down"
  alarm_description   = "The alert router is not answering its health check. Alerts from AWS and Azure are NOT being delivered. severity=critical"
  namespace           = "AWS/Route53"
  metric_name         = "HealthCheckStatus"
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 3
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching"

  dimensions = {
    HealthCheckId = aws_route53_health_check.router[0].id
  }

  alarm_actions = [aws_sns_topic.deadman[0].arn]
  ok_actions    = [aws_sns_topic.deadman[0].arn]
}
