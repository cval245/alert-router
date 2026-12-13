# Alert router

A small self-hosted replacement for the paging part of PagerDuty/Rootly. One
Azure Function App takes alerts from **AWS CloudWatch** and **Azure Monitor**,
deduplicates them, and delivers them to **Microsoft Teams**, **email** and
**mobile push**. Critical alerts are re-sent until someone acknowledges them.

```
CloudWatch alarms ──► EventBridge / SNS ──┐
                                          ├──► Function App ──► Teams card
Azure Monitor ──► action group webhook ───┤    (Azure)     ──► email (Azure Communication Services)
                                          │        │       ──► push (ntfy)
anything else ──► POST /api/ingest/generic┘        │
                                             Table Storage (state + history)

Route 53 health check (AWS) ──► /api/health ──► emails you directly if the router is down
```

## How an alert behaves

| Severity | Comes from | Delivered to | Repeats |
|---|---|---|---|
| critical | Azure Sev0–1, CloudWatch alarms (default) | Teams, email, push | every 10 min, up to 6 times, until acknowledged |
| warning | Azure Sev2, `severity=warning` | Teams, email | no |
| info | Azure Sev3–4, `severity=info` | Teams | no |

- The same alert firing again while it is open is counted, not re-sent.
- **Acknowledge** (button on the Teams card, link in the email, action on the
  push notification) stops the reminders and posts who took it.
- When the source reports recovery, a "resolved" message goes to the same channels.
- If every channel fails, the alert is retried each minute until one succeeds.
- CloudWatch alarms carry no severity. They default to critical; put
  `severity=warning` or `severity=info` in the alarm description to change one.

## Setup

You need [Terraform](https://developer.hashicorp.com/terraform/install), the
[Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli),
[Azure Functions Core Tools v4](https://learn.microsoft.com/azure/azure-functions/functions-run-local)
and AWS credentials in your shell. Commands below are PowerShell.

### 1. Create the Teams webhook

In the channel that should receive alerts: **⋯ → Workflows → "Send webhook
alerts to a channel"**, finish the wizard and copy the URL it gives you.

### 2. Create the Azure side

```powershell
cd infra/azure
Copy-Item terraform.tfvars.example terraform.tfvars   # then edit it
az login
terraform init
terraform apply
```

### 3. Deploy the code

```powershell
cd ../..
func azure functionapp publish (terraform -chdir=infra/azure output -raw function_app_name) --python
```

Within a minute `terraform -chdir=infra/azure output -raw health_url` should
answer `router-ok`.

### 4. Set up phones

Install the [ntfy app](https://ntfy.sh) and subscribe to the topic from
`terraform -chdir=infra/azure output -raw ntfy_subscribe_url`. In the app, let
max-priority notifications override Do Not Disturb so critical alerts wake you.

### 5. Send a test alert

```powershell
$url = terraform -chdir=infra/azure output -raw generic_ingest_url
Invoke-RestMethod -Method Post -Uri $url -ContentType application/json `
  -Body '{"title":"Test alert","severity":"critical","description":"Please acknowledge me","dedup_key":"test-1"}'
# and clear it:
Invoke-RestMethod -Method Post -Uri $url -ContentType application/json `
  -Body '{"title":"Test alert","status":"resolved","dedup_key":"test-1"}'
```

### 6. Connect AWS

```powershell
cd infra/aws
terraform init
terraform apply `
  -var region=us-east-1 `
  -var "router_hostname=$(terraform -chdir=../azure output -raw router_hostname)" `
  -var "ingest_token=$(terraform -chdir=../azure output -raw ingest_token)" `
  -var 'deadman_emails=["you@example.com"]'
```

Each `deadman_emails` address gets a confirmation email from AWS that must be
clicked. To prove the AWS path end to end, flip any alarm by hand:

```powershell
aws cloudwatch set-alarm-state --alarm-name "<an alarm>" --state-value ALARM --state-reason "router test"
```

For more AWS regions, apply the stack again per region (separate state or
workspace) with `deadman_emails` left empty.

## What gets routed

- **Azure:** every alert fired in the subscription, through an alert processing
  rule. Set `route_all_subscription_alerts = false` to attach the
  `action_group_id` output to chosen alert rules instead.
- **AWS:** every CloudWatch alarm entering or leaving `ALARM` in the region,
  through an EventBridge rule (auto scaling's own `TargetTracking-` alarms are
  skipped). Set `forward_all_alarms = false` to opt in per alarm by using the
  `critical_topic_arn` / `warning_topic_arn` outputs as alarm **and** OK actions.
- **Anything else:** POST JSON to `generic_ingest_url`. Fields: `title`
  (required), `status` (`firing`/`resolved`), `severity`, `dedup_key`,
  `description`, `resource`, `link`, `source`. Reuse the same `dedup_key` to
  resolve.

`terraform -chdir=infra/azure output -raw status_page_url` shows open alerts
and the last 100 events.

## Tuning

All behaviour is Terraform variables in `infra/azure/variables.tf`: which
channels each severity uses (`channels`), which severities repeat
(`repeat_severities`), how often and how many times (`repeat_minutes`,
`max_repeats`), and where reminders go (`reminder_channels`).

## Things to know

- **Email is the weakest channel.** The Azure-managed sender domain is capped
  at 5 emails a minute and 10 an hour for the whole subscription, and cannot be
  raised. That is why reminders skip email by default. Verifying your own
  domain in Azure Communication Services lifts it to 30/min and 100/hour.
- **Push goes through the public ntfy.sh server** unless you set `ntfy_server`.
  The topic name is the only secret, and alert titles pass through a third
  party. Self-host ntfy or turn off `enable_push` if that is not acceptable.
- **The webhook URLs contain secrets**, and so does Terraform state. Keep state
  somewhere private; rotate by tainting `random_password.ingest_token`.
- **Anyone who can see an alert can acknowledge it.** There are no user
  accounts; the name on an acknowledgement is whatever was typed.
- **The dead-man's switch only covers the router.** It emails you if the
  Function App or its timer stops; it does not detect a broken Teams workflow.

## Running the tests

```powershell
python -m venv .venv; .venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest tests
```

## Layout

| Path | What |
|---|---|
| `function_app.py` | Trigger bindings (4 HTTP routes, 1 timer) |
| `router/parsers.py` | CloudWatch, Azure Monitor and generic payloads → one alert shape |
| `router/core.py` | Dedup, acknowledge, reminders, resolve |
| `router/notify.py` | Teams, email and push delivery |
| `router/store.py` | Table Storage state and history |
| `router/handlers.py` | HTTP endpoints, status page, health |
| `infra/azure`, `infra/aws` | Terraform for each cloud |

## License

[MIT](LICENSE)
