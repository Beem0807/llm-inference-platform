# dynamo-platform/

The control plane for inference graphs: three Helm releases, all running on
the platform's core nodes.

| File | Release | Wave | What it does |
|------|---------|------|--------------|
| [grove.yaml](grove.yaml) | Grove `v0.2.0-beta1` | 1 | Turns a multinode component into a PodCliqueSet, and a TP pair into a PodGang: both pods, or neither |
| [kai-scheduler.yaml](kai-scheduler.yaml) | KAI Scheduler `v0.17.0` | 1 | Places each PodGang as a unit. Only pods that name it as their scheduler use it; the rest of the cluster keeps kube-scheduler. |
| [dynamo-platform.yaml](dynamo-platform.yaml) | Dynamo platform `1.7.1` | 2 | The operator and its CRDs. It turns a `DynamoGraphDeployment` ([serving/](../serving/)) into pods. It also creates the PodMonitors for the frontend and workers. |

- **Versions.** Grove and KAI are pinned to the versions Dynamo 1.7.1 declares,
  not their latest releases
  ([compatibility.md](../../docs/compatibility.md#grove-and-kai-versions)).
- **No etcd or NATS.** Dynamo 1.7 finds workers through the Kubernetes API, so
  both stay off
  ([compatibility.md](../../docs/compatibility.md#discovery-without-etcd-or-nats)).
- **Webhook certificates.** The Dynamo and Grove operators generate their own,
  so ArgoCD is told to ignore `caBundle`
  ([compatibility.md](../../docs/compatibility.md#webhook-certificates)).
- **Hook Jobs.** The Dynamo chart's preflight hooks carry their own core-node
  affinity. Without it they stay Pending and block the sync
  ([compatibility.md](../../docs/compatibility.md#placement)).
