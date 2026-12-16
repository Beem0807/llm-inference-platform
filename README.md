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

---

## Concepts, and where each one lives

| Concept | What it does here | Where |
|---------|-------------------|-------|
| **Separate GPU node pools** | `llm-gpu-prefill` (2 × g6.2xlarge) and `llm-gpu-decode` (2 × g6.xlarge) Karpenter NodePools, one L4 per node (same-sized g5 with an A10G when AWS is out of g6), capped at 4 nodes each. Tainted, and scaled to zero when idle. Plus an `llm-cpu` pool for the frontend and Mooncake. | [gitops/nodepools/](gitops/nodepools/nodepools.yaml) |
| **NVIDIA GPU Operator** | Device plugin, GPU feature discovery, DCGM metrics. Drivers come from the EKS NVIDIA AMI. | [gitops/gpu-operator/](gitops/gpu-operator/gpu-operator.yaml) |
| **NVIDIA Dynamo** | Operator + `DynamoGraphDeployment`: OpenAI-compatible frontend and KV-aware router | [gitops/dynamo-platform/](gitops/dynamo-platform/dynamo-platform.yaml), [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **SGLang** | The inference engine inside every prefill and decode worker | [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **Disaggregated prefill / decode** | Prompt processing and token generation run on separate workers and separate nodes | [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **Tensor parallelism** | TP=2 on each side, one model shard per node, across two nodes | [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **Model loading** | `config/model.yaml` names the served model. A script on a laptop uploads a pinned revision to S3, and the workers stream the weights from there straight into GPU memory with the Run:ai Model Streamer; the two ranks of a TP pair split the reading and share the tensors. No shared volume and no copy step. | [config/model.yaml](config/model.yaml), [gitops/model-store/](gitops/model-store/model-store-aws.yaml), [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml), [scripts/upload-model.sh](scripts/upload-model.sh) |
| **Grove + KAI Scheduler** | Gang-schedules both pods of a TP pair together, or neither | [grove.yaml](gitops/dynamo-platform/grove.yaml), [kai-scheduler.yaml](gitops/dynamo-platform/kai-scheduler.yaml) |
| **KV transfer** | Mooncake's transfer engine moves the KV cache from prefill to decode workers, over TCP | [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **HiCache** | Three KV cache tiers on the prefill workers: GPU memory → 6 GB of pinned host RAM per rank → Mooncake | [gitops/serving/qwen3-disagg.yaml](gitops/serving/qwen3-disagg.yaml) |
| **Mooncake** | A master and a standalone 8 GB store hold HiCache's third tier, shared by the prefill ranks. The router subscribes to the master's KV events. | [gitops/mooncake/](gitops/mooncake/mooncake.yaml) |
| **Ingress** | Public ALB at `llm.platform.<domain>`, TLS, exact paths `/v1/chat/completions` and `/v1/models` only, IP-allowlisted from the cluster Secret. Plus a smoke test. | [gitops/ingress/](gitops/ingress/frontend-ingress.yaml), [scripts/smoke-test.sh](scripts/smoke-test.sh) |
| **Observability** | PodMonitors for the frontend, workers and Mooncake, a Grafana dashboard (latency, prefill/decode, cache tiers, GPUs) and Slack alerts, on the platform's Prometheus stack | [gitops/monitoring/](gitops/monitoring/) |

---

## The model

**Served: [`Qwen/Qwen3-0.6B`](https://huggingface.co/Qwen/Qwen3-0.6B)** at
commit `c1899de2`, 1.5 GB, Apache 2.0, ungated.

The subject of this repository is the serving stack, not the model. A small
model keeps the upload to minutes, loads in seconds, keeps each GPU demo
short, and means a failure is about the stack rather than memory.

The trade-off: **at this size the topology is shown working, not needed.**
Qwen3-0.6B fits on one L4 many times over, so tensor parallelism across two
nodes and separate prefill and decode workers add network hops without a
benefit; one GPU would serve it faster. The stack is built for models that need
it, whose weights and KV cache outgrow one GPU. Answers and tool calls are
also weak at 0.6B.

**Defined, not served: [`Qwen/Qwen3-8B`](https://huggingface.co/Qwen/Qwen3-8B)**
at commit `b968826d`, 16.4 GB. It is in `config/model.yaml` as an example of
a model where TP=2 does real work: on one L4 its weights leave room for about
28k tokens of KV cache, across two about 165k per decode rank. It is not
uploaded and has not been run here; its memory settings are computed from its
`config.json`, not measured. Switching to it is an upload and one line
([Changing the model](docs/deployment.md#changing-the-model)).

Details for both: [The model](docs/compatibility.md#the-model).

---

## Architecture

### The whole system

What this repository adds to the platform cluster, where each piece runs, and
how the model gets from Hugging Face to the GPUs.

```mermaid
flowchart TB
  subgraph laptop["Operator's machine"]
    upload["scripts/upload-model.sh"]
  end
  hf[("Hugging Face<br/>Qwen/Qwen3-0.6B @ c1899de2")]

  subgraph git["GitHub"]
    llmrepo["llm-inference-platform<br/>gitops/ + config/model.yaml"]
    eksrepo["eks-gitops-platform<br/>optional/llm/ + charts/raw"]
  end

  subgraph aws["AWS account"]
    s3[("S3 bucket<br/>model/revision/")]
    iam["IAM role<br/>llm-model-reader<br/>(read-only)"]

    subgraph eks["EKS cluster"]
      secret["ArgoCD cluster Secret<br/>llm-serving=enabled"]

      subgraph platform["Platform services (eks-gitops-platform)"]
        argocd["ArgoCD"]
        karpenter["Karpenter"]
        xp["Crossplane<br/>provider-aws-s3"]
        lbc["AWS LB Controller<br/>+ ExternalDNS"]
        prom["Prometheus, Grafana,<br/>Alertmanager"]
      end

      subgraph core["Core node group: this repo's operators"]
        gpuop["GPU Operator"]
        dynop["Dynamo operator"]
        grovekai["Grove + KAI Scheduler"]
      end

      subgraph cpupool["llm-cpu pool"]
        fe["Dynamo frontend<br/>+ KV router"]
        mc[("Mooncake<br/>master + store")]
      end

      subgraph prefillpool["llm-gpu-prefill: 2 × g6.2xlarge"]
        p["prefill TP=2<br/>HiCache L1/L2"]
      end

      subgraph decodepool["llm-gpu-decode: 2 × g6.xlarge"]
        d["decode TP=2"]
      end
    end

    alb["ALB<br/>llm.platform.domain<br/>IP allowlist"]
  end

  client["Client"] -->|HTTPS| alb --> fe

  upload -->|download| hf
  upload -->|upload, _COMPLETE last| s3
  upload -->|label| secret

  eksrepo -->|optional/llm app-of-apps| argocd
  llmrepo -->|ApplicationSets| argocd
  secret -.->|gates serving| argocd
  argocd --> core
  argocd -->|NodePools| karpenter
  argocd -->|Bucket| xp
  argocd -->|DGD| dynop
  xp --> s3
  dynop -->|Grove gang + KAI| grovekai
  grovekai --> p
  grovekai --> d
  karpenter -.->|launches| prefillpool
  karpenter -.->|launches| decodepool
  karpenter -.->|launches| cpupool
  lbc --> alb

  iam -.->|IRSA: model-reader SA| p
  iam -.->|IRSA| d
  iam -.->|IRSA| fe
  s3 -->|Run:ai Model Streamer| p
  s3 -->|Run:ai Model Streamer| d
  s3 -->|tokenizer, config| fe

  fe -->|prompt| p
  p -->|KV cache, Mooncake TE over TCP| d
  d -->|tokens| fe
  p <-->|HiCache L3| mc
  mc -.->|KV events| fe

  prom -.->|scrapes| fe
  prom -.->|scrapes| p
  prom -.->|scrapes| d
  prom -.->|scrapes| mc
```

### The request path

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
    mc[("Mooncake<br/>master + store")]
  end

  s3[("S3<br/>pinned model")] -.->|Run:ai Model Streamer| prefill
  s3 -.->|Run:ai Model Streamer| decode
  s3 -.->|tokenizer, config| fe

  alb --> fe
  fe -->|prompt| prefill
  prefill -->|KV cache via Mooncake TE| decode
  decode -->|tokens| fe
  prefill <-->|HiCache L3 pages| mc
  mc -.->|KV events| fe
```

---

## Documentation

| | |
|-|-|
| [docs/compatibility.md](docs/compatibility.md) | Pinned versions and the upstream facts each layer relies on |
| [docs/demo-tradeoffs.md](docs/demo-tradeoffs.md) | What was simplified for a demo, and what production would do instead |
| [docs/deployment.md](docs/deployment.md) | Prerequisites, enabling, and checking each part works |
| [gitops/README.md](gitops/README.md) | Sync order, on/off switches, and a README in each folder for what it deploys |
| [config/](config/), [scripts/](scripts/) | The model definition, and the upload, smoke-test and verify scripts |

---

## Verified Platform Evidence

Deployed to a real EKS cluster through the platform's ArgoCD and run end to
end: GPU nodes provisioned by Karpenter, weights streamed from S3, prefill and
decode each running TP=2 across two nodes, KV cache moved between them by
Mooncake's transfer engine, and requests answered through the ALB.

Screenshots captured from that deployment. What was simplified for a demo, and
what production would do instead, is in
[docs/demo-tradeoffs.md](docs/demo-tradeoffs.md).

### GitOps - the serving application Synced / Healthy

![ArgoCD serving application](docs/images/argo-apps.png)

The `DynamoGraphDeployment` and what the operators build from it: Grove's
PodCliqueSet, a PodClique per role, the scaling groups for the two TP pairs,
and the KAI PodGang that schedules each pair as a unit.

### Capacity - GPU nodes provisioned by Karpenter

![GPU nodes](docs/images/gpu-nodes.png)

Two prefill nodes, two decode nodes and two CPU nodes for the frontend and
Mooncake, spread across two zones. The prefill pair runs on g5.2xlarge and the
decode pair on one g6.xlarge and one g5.xlarge: g6 capacity was short in
ap-south-1 at the time, and the node pools fall back to g5
([Node pools](docs/compatibility.md#node-pools)).

### Topology - disaggregated prefill / decode, TP=2 across nodes

![Serving pods](docs/images/serving-pods.png)

Each role is a leader (`ldr`) and a worker (`wkr`) on different nodes, one GPU
each. The frontend and the Mooncake master and store run on the CPU nodes.

### Model loading - weights from S3, HiCache L2 allocated

![Model load](docs/images/model-load.png)

The prefill leader loads `s3://…/qwen3-0.6b/<revision>` through the Run:ai
streamer (311 tensors in about a second) and allocates its 6 GB host tier
(L2), 104,640 tokens per rank.

### Serving - a chat completion through the ALB

![Chat completion](docs/images/completion.png)

The request and the response together: OpenAI-compatible
`/v1/chat/completions` on the public endpoint, answered by Qwen3-0.6B with
token usage.

### Monitoring - serving under load

![LLM dashboard, serving](docs/images/dashboard.png)

The frontend's view with eight clients sending requests back to back: 1.41
requests/s, p95 time to first token 456 ms, p95 inter-token latency 74.5 ms,
no errors. Inter-token latency is the cost of TP=2 across two nodes over TCP:
every token needs NCCL all-reduces between the nodes.

### Monitoring - HiCache, Mooncake and GPUs

![LLM dashboard, cache and GPUs](docs/images/dashboard-cache.png)

Repeated rounds of 30 long documents, more than the prefill GPU cache holds:
prompt tokens served from Mooncake (`storage_hit`) and the GPU (`device_hit`),
the host tier (L2) near full, KV pages written to Mooncake, and the store's
allocation and evictions. The GPU row shows utilisation, memory and power per
node: decode's static pool (weights and KV cache) is 85% of GPU memory
(`--mem-fraction-static`), prefill's 20%.
