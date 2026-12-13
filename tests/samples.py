"""Representative payloads from each source."""
import copy
import json

AZURE_ALERT_ID = "/subscriptions/1111/providers/Microsoft.AlertsManagement/alerts/aaaa0a0a-bb1b-cc2c-dd3d-eeeeee4e4e4e"


def azure(condition="Fired", severity="Sev1"):
    return {
        "schemaId": "azureMonitorCommonAlertSchema",
        "data": {
            "essentials": {
                "alertId": AZURE_ALERT_ID,
                "alertRule": "vm-high-cpu",
                "severity": severity,
                "signalType": "Metric",
                "monitorCondition": condition,
                "monitoringService": "Platform",
                "alertTargetIDs": [
                    "/subscriptions/1111/resourcegroups/prod/providers/microsoft.compute/virtualmachines/web-01"
                ],
                "configurationItems": ["web-01"],
                "originAlertId": "3f2d4487_prod_microsoft.insights_metricAlerts_vm-high-cpu_-117781227",
                "firedDateTime": "2026-12-13T11:58:24.3713213Z",
                "description": "CPU is pegged",
                "essentialsVersion": "1.0",
                "alertContextVersion": "1.0",
            },
            "alertContext": {
                "properties": None,
                "conditionType": "SingleResourceMultipleMetricCriteria",
                "condition": {
                    "windowSize": "PT5M",
                    "allOf": [
                        {
                            "metricName": "Percentage CPU",
                            "metricNamespace": "Microsoft.Compute/virtualMachines",
                            "operator": "GreaterThan",
                            "threshold": "90",
                            "timeAggregation": "Average",
                            "dimensions": [],
                            "metricValue": 97.2,
                        }
                    ],
                },
            },
        },
    }


ALARM_ARN = "arn:aws:cloudwatch:us-east-1:123456789012:alarm:api 5xx rate"

_CLASSIC = {
    "AlarmName": "api 5xx rate",
    "AlarmDescription": "5xx responses from the public API",
    "AWSAccountId": "123456789012",
    "NewStateValue": "ALARM",
    "NewStateReason": "Threshold Crossed: 1 datapoint [42.0] was greater than the threshold (5.0).",
    "StateChangeTime": "2026-12-13T11:59:00.000+0000",
    "Region": "US East (N. Virginia)",
    "AlarmArn": ALARM_ARN,
    "OldStateValue": "OK",
    "Trigger": {
        "MetricName": "HTTPCode_Target_5XX_Count",
        "Namespace": "AWS/ApplicationELB",
        "Dimensions": [{"name": "LoadBalancer", "value": "app/api/abc123"}],
    },
}

_EVENTBRIDGE = {
    "version": "0",
    "id": "c4c1c1c9-6542-e61b-6ef0-8c4d36933a92",
    "detail-type": "CloudWatch Alarm State Change",
    "source": "aws.cloudwatch",
    "account": "123456789012",
    "time": "2026-12-13T11:59:00Z",
    "region": "us-east-1",
    "resources": [ALARM_ARN],
    "detail": {
        "alarmName": "api 5xx rate",
        "state": {"value": "ALARM", "reason": "Threshold Crossed", "timestamp": "2026-12-13T11:59:00.000+0000"},
        "previousState": {"value": "OK", "reason": "fine"},
        "configuration": {
            "description": "5xx responses from the public API",
            "metrics": [
                {
                    "id": "m1",
                    "metricStat": {
                        "metric": {
                            "namespace": "AWS/ApplicationELB",
                            "name": "HTTPCode_Target_5XX_Count",
                            "dimensions": {"LoadBalancer": "app/api/abc123"},
                        },
                        "period": 60,
                        "stat": "Sum",
                    },
                    "returnData": True,
                }
            ],
        },
    },
}


def sns(message, subject="ALARM", topic="arn:aws:sns:us-east-1:123456789012:alerts-critical"):
    return {
        "Type": "Notification",
        "MessageId": "22b80b92-fdea-4c2c-8f9d-bdfb0c7bf324",
        "TopicArn": topic,
        "Subject": subject,
        "Message": message if isinstance(message, str) else json.dumps(message),
        "Timestamp": "2026-12-13T11:59:01.000Z",
    }


def classic_alarm(state="ALARM", description=None):
    msg = copy.deepcopy(_CLASSIC)
    msg["NewStateValue"] = state
    if description is not None:
        msg["AlarmDescription"] = description
    return sns(msg)


def eventbridge_alarm(state="ALARM"):
    msg = copy.deepcopy(_EVENTBRIDGE)
    msg["detail"]["state"]["value"] = state
    return sns(msg, subject=None)
