# namespaces/

Creates this repository's five namespaces through the platform's
`charts/namespaces` chart. Wave -1, so they exist before anything deploys into
them.

| Namespace | Holds |
|-----------|-------|
| `gpu-operator` | NVIDIA GPU Operator. Labelled privileged, because its DaemonSets need host access. |
| `dynamo-system` | Dynamo operator and Grove, the control plane for inference graphs |
| `kai-scheduler` | KAI Scheduler |
| `kai-resource-reservation` | KAI's reservation ServiceAccount and RoleBinding, for GPU-sharing reservation pods (none here: every request is a whole GPU). Created here rather than by KAI's chart, so one Application owns it. |
| `llm-serving` | The inference graph, Mooncake, and the model's Crossplane S3 bucket |

Dashboards and alert rules go into the platform's existing `monitoring`
namespace.

The list must match the destinations in the platform's
`optional/llm/llm-project.yaml`. [scripts/verify.py](../../scripts/verify.py)
checks every Application against the same list.
