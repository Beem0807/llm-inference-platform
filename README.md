# LLM Inference Platform

Disaggregated, tensor-parallel LLM serving on EKS with **NVIDIA Dynamo** and
**SGLang**, built **on top of**
[eks-gitops-platform](https://github.com/Beem0807/eks-gitops-platform). It
serves an OpenAI-compatible `/v1/chat/completions` endpoint.

This repository is a **platform consumer**, like
[mlops-platform](https://github.com/Beem0807/mlops-platform). It brings no
cluster, ingress controller, or observability stack of its own. It adds GPU node
pools, the inference operators, and the inference graph, and it reconciles only
when the platform's `optional/llm/` Application is applied.

> **Status: phase 2, serving, written and validated offline.** Node pools,
> GPU Operator, Grove, KAI, the Dynamo operator, the S3 → EFS model cache and
> the disaggregated TP=2 graph are defined and checked against their charts and
> CRD schemas. Not yet
> run on a cluster: the G-instance quota is pending. Serving is switched on by
> a cluster-Secret label ([docs/deployment.md](docs/deployment.md#turning-serving-on-and-off)).
> Version pins, findings and open checks are in [docs/compatibility.md](docs/compatibility.md).

---

## Concepts, and where each one lives

| Concept | What it does here | Where |
|---------|-------------------|-------|
| **Separate GPU node pools** | `llm-gpu-prefill` and `llm-gpu-decode` Karpenter NodePools, 2 × g6.xlarge (1× L4) each, with room for a second pair during rollouts. Tainted, and scaled to zero when idle. Plus an `llm-cpu` pool for the frontend. | [gitops/nodepools/](gitops/nodepools/nodepools.yaml) |
| **NVIDIA GPU Operator** | Device plugin, GPU feature discovery, DCGM metrics. Drivers come from the EKS NVIDIA AMI. | [gitops/gpu-operator/](gitops/gpu-operator/gpu-operator.yaml) |
| **NVIDIA Dynamo** | Operator + `DynamoGraphDeployment`: OpenAI frontend, KV-aware router, Planner | [gitops/dynamo-platform/](gitops/dynamo-platform/dynamo-platform.yaml), [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **SGLang** | The inference engine inside every prefill and decode worker | [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **Disaggregated prefill / decode** | Prompt processing and token generation run on separate workers and separate nodes | [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **Tensor parallelism** | TP=2 on each side, one model shard per node, across two nodes | [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **Model storage** | `config/model.yaml` lists the staged models and names the served one. A script on a laptop uploads a pinned revision to S3, and a Job per model copies it into a shared EFS volume that every pod mounts read-only. Changing the model takes two pull requests, stage then serve, and the workers roll over with no downtime. | [config/model.yaml](config/model.yaml), [gitops/model-store/](gitops/model-store/model-store-aws.yaml), [scripts/upload-model.sh](scripts/upload-model.sh) |
| **Grove + KAI Scheduler** | Gang-schedules both pods of a TP pair together, or neither | [grove.yaml](gitops/dynamo-platform/grove.yaml), [kai-scheduler.yaml](gitops/dynamo-platform/kai-scheduler.yaml) |
| **NIXL** | Moves the KV cache from prefill to decode workers (over TCP here) | [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **HiCache** | KV cache tiers on prefill: GPU memory → host RAM → Mooncake | `gitops/serving/` *(phase 4)* |
| **Mooncake** | Shared KV store backing HiCache's third tier. The router routes on what it holds. | `gitops/mooncake/` *(phase 4)* |
| **Ingress** | Public ALB, IP-allowlisted, TLS, `/v1/chat/completions` | `gitops/ingress/` *(phase 3)* |
| **Observability** | Dashboards and alerts on the platform's Prometheus / Grafana / Alertmanager | `gitops/monitoring/` *(phase 5)* |
| **Autoscaling** | Dynamo Planner scales prefill and decode independently against SLA targets | `gitops/serving/` *(phase 5)* |

Model: [`Qwen/Qwen3-0.6B`](https://huggingface.co/Qwen/Qwen3-0.6B) at commit
`c1899de2`. It's Apache 2.0, ungated, and 1.5 GB: small on purpose
([finding 20](docs/compatibility.md#20-qwen3-06b-small-enough-to-make-the-model-irrelevant)).

---

## Architecture

```mermaid
flowchart LR
  client["Client<br/>(allowlisted IP)"] -->|HTTPS<br/>/v1/chat/completions| alb["ALB<br/>(platform's LB controller)"]

  subgraph serving["llm-serving"]
    fe["Dynamo Frontend<br/>+ KV-aware router"]
    subgraph prefill["gpu-prefill pool"]
      p0["prefill rank 0<br/>L4"] <-->|TP=2| p1["prefill rank 1<br/>L4"]
    end
    subgraph decode["gpu-decode pool"]
      d0["decode rank 0<br/>L4"] <-->|TP=2| d1["decode rank 1<br/>L4"]
    end
    mc[("Mooncake<br/>KV store")]
    planner["Planner"]
    efs[("EFS<br/>model cache")]
  end

  s3[("S3<br/>pinned model")] -->|copy Job| efs
  efs -.->|read-only| prefill
  efs -.->|read-only| decode

  alb --> fe
  fe -->|prompt| prefill
  prefill -->|KV cache via NIXL| decode
  decode -->|tokens| fe
  prefill <-->|HiCache tier 3| mc
  planner -.->|scale| prefill
  planner -.->|scale| decode
```

---

## Documentation

| | |
|-|-|
| [docs/compatibility.md](docs/compatibility.md) | Pinned versions, findings with evidence, open on-cluster checks |
| [docs/demo-tradeoffs.md](docs/demo-tradeoffs.md) | What was simplified to keep the GPU bill near $3/hr, and what production would do |
| [docs/deployment.md](docs/deployment.md) | Prerequisites (GPU quota, platform changes) and enabling |
