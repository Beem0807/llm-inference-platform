# gitops/

Everything ArgoCD deploys. The platform repository's
`optional/llm/llm-platform.yaml` points an app-of-apps at this directory
(`recurse: true`). Each file holds one or more ApplicationSets, and each
ApplicationSet generates one Application per cluster.

## Order and switches

Sync waves order the ApplicationSets. Labels on the ArgoCD cluster Secret
decide which ones generate anything. With no label set, only the always-on
column runs, and no GPU node is launched.

| Wave | Folder | What | Runs when |
|------|--------|------|-----------|
| -1 | [namespaces/](namespaces/) | `gpu-operator`, `dynamo-system`, `kai-scheduler`, `kai-resource-reservation`, `llm-serving` | always |
| 0 | [nodepools/](nodepools/) | Karpenter pools: prefill GPUs, decode GPUs, CPU | always |
| 1 | [gpu-operator/](gpu-operator/) | Device plugin, feature discovery, DCGM metrics | always |
| 1 | [dynamo-platform/](dynamo-platform/) | Grove and KAI Scheduler | always |
| 2 | [dynamo-platform/](dynamo-platform/) | Dynamo operator and CRDs | always |
| 3 | [model-store/](model-store/) | S3 bucket for the model (Crossplane) | always |
| 9 | [mooncake/](mooncake/) | Mooncake master and store | `llm-serving=enabled` |
| 10 | [serving/](serving/) | The inference graph, loading the model from S3 | `llm-serving=enabled` |
| 11 | [ingress/](ingress/) | Public ALB | `llm-serving=enabled` |
| 12 | [monitoring/](monitoring/) | Dashboard and GPU alerts | always |
| 12 | [monitoring/](monitoring/) | Serving alerts | `llm-serving=enabled` |

`llm-serving=enabled` is the switch for GPU spend.
[scripts/upload-model.sh](../scripts/) sets it once the served model is in S3;
removing it by hand turns serving off. [docs/deployment.md](../docs/deployment.md) walks
through both.

## Conventions

- **Sources.** Upstream charts are pinned to exact versions. Everything else
  goes through the platform's `charts/raw`, which renders a list of manifests
  as-is.
- **Templating.** Every ApplicationSet uses `goTemplate` with
  `missingkey=error`, so a missing annotation fails generation instead of
  rendering as an empty string.
- **Placement.** Operators and controllers run on the platform's core nodes.
  The inference graph and Mooncake run on this repo's own pools.
- **Deletion.** Every generated Application carries ArgoCD's resources
  finalizer, so removing it deletes what it deployed. The operators and the
  namespaces are the exception and are left in place: a cascade has no order
  between Applications, and the Dynamo operator has to be running to process
  the graph's own deletion. `verify.py` checks both.
- **Project.** Everything is in the `llm` AppProject. Its allowed namespaces
  and sources are mirrored in [scripts/verify.py](../scripts/verify.py), which
  CI runs.
