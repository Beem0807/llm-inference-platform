# monitoring/

A Grafana dashboard and Slack alerts, on the platform's existing Prometheus,
Thanos, Grafana and Alertmanager. There is no second monitoring stack.

| File | ApplicationSet | Runs when | Creates |
|------|----------------|-----------|---------|
| [llm-dashboard.yaml](llm-dashboard.yaml) | `llm-dashboard` | always | ConfigMap `llm-inference-dashboard`, which Grafana shows as **LLM Inference - Dynamo + SGLang** |
| [llm-alerts.yaml](llm-alerts.yaml) | `llm-alerts-serving` | `llm-serving=enabled` | PrometheusRule `llm-serving`: model, errors, latency, KV transfer, restarts, Mooncake |
| [llm-alerts.yaml](llm-alerts.yaml) | `llm-alerts-gpu` | always | PrometheusRule `llm-gpu`: GPU nodes with nothing on them, XID errors |

The serving alerts are gated so that switching serving off doesn't report the
model as down. The idle-GPU alert stays on, because that is exactly when idle
GPUs cost money.

## Where the metrics come from

| Metrics | Scraped by |
|---------|------------|
| `dynamo_frontend_*`, `dynamo_component_router_*` | The Dynamo chart's frontend PodMonitor ([dynamo-platform/](../dynamo-platform/)) |
| `sglang:*` | The Dynamo chart's worker PodMonitor |
| `master_*` | The Mooncake PodMonitor ([mooncake/](../mooncake/)) |
| `DCGM_FI_*` | The GPU Operator's ServiceMonitor ([gpu-operator/](../gpu-operator/)) |
| `kube_*` | The platform's kube-state-metrics |

## Conventions the platform requires

Each of these fails silently if it's missing: the object exists, and nothing
uses it. [scripts/verify.py](../../scripts/verify.py) checks all three.

- PodMonitors and PrometheusRules carry `release: prometheus`.
- Every alert carries `notify: slack`, the label the platform's
  AlertmanagerConfig routes on.
- The dashboard ConfigMap carries `grafana_dashboard: "1"` and holds valid
  JSON.

Grafana and Prometheus `{{...}}` placeholders are written as
``{{ `{{status}}` }}``, because ArgoCD renders the values as a Go template
first.

[compatibility.md, Monitoring](../../docs/compatibility.md#monitoring)
has the details, and
[deployment.md, section 7](../../docs/deployment.md#7-dashboards-and-alerts) lists
what each alert means. V18 is the on-cluster check that every target is
scraped.
